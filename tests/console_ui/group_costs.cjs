/* Standalone offline regression for the group-cost editor and the shared break-even summary.
 * The harness page loads only group-costs.js, its stylesheet and the shared built styles, then drives
 * the component against a stateful mock of GET/PUT /group-costs. The real backend is being integrated
 * in parallel and is not required here; no upstream, credentials or network are involved. */
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');
const { createRequire } = require('node:module');
const root = path.resolve(__dirname, '../..');
const { chromium } = createRequire(path.join(root, 'ui/package.json'))(process.env.HELPER_PLAYWRIGHT_PATH || 'playwright-core');

(async () => {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'helper-group-costs-'));
  const xssText = '<img src=x onerror=window.__xss=1>';
  const initial = () => ({
    groups: [
      { id: 1, name: '主力按量分组' },
      { id: 2, name: `${xssText}恶意分组` },
      { id: 3, name: '备用分组' },
    ],
    start_date: '2026-11-22', end_date: '2026-12-21', annual_start_date: '2025-12-22',
    subscriptions: [
      { platform: 'openai', name: 'OpenAI', paid_cny: '300.00', entries: 2, annual: false, annual_paid_cny: '1200.00', annual_entries: 3 },
      { platform: 'gemini', name: 'Gemini', paid_cny: null, entries: 0, annual: false, annual_paid_cny: null, annual_entries: 0 },
      { platform: 'kimi', name: 'Kimi', paid_cny: null, entries: 0, annual: false, annual_paid_cny: '1000.00', annual_entries: 1 },
      // A September receipt is inside the Dec 21 annual window but not the last 30 days.
      { platform: 'zhipu', name: '智谱 GLM', paid_cny: null, entries: 0, annual: false, annual_paid_cny: '1200.00', annual_entries: 1 },
    ],
    items: [
      { cost_id: 'c1', name: 'Claude 团队订阅', cny_amount: '500.00' },
      { cost_id: 'c2', name: `${xssText}恶意成本项`, cny_amount: '200.00' },
    ],
    allocations: [
      // Older rows can still carry a legal range, but the editor neither displays nor writes it.
      { group_id: 1, fixed_cny: '300.00', shares: [], lower_multiplier: '0.4', upper_multiplier: '0.6' },
      { group_id: 2, fixed_cny: null, shares: [{ cost_id: 'c1', percent: '30' }, { cost_id: 'c2', percent: '60' }], public_meter: true, public_details: true },
      { group_id: 99, fixed_cny: '88.00', shares: [{ cost_id: 'gone1', percent: '40' }], public_meter: true, public_details: true },
    ],
  });
  let config = initial();
  let version = 1;
  const mode = { failGet: 0, conflict: false, noEtag: false, failPut: 0 };
  const writes = [], requests = [], errors = [], resources = [];
  const etag = () => `"v${version}"`;
  const snapshot = () => JSON.parse(JSON.stringify(config));

  const server = http.createServer(async (req, res) => {
    const url = new URL(req.url, 'http://localhost');
    if (url.pathname === '/_helper/api/admin/group-costs') {
      requests.push({ method: req.method, ifMatch: req.headers['if-match'] });
      let result = {}, code = 200, extra = {};
      if (req.method === 'GET') {
        if (mode.failGet) { code = mode.failGet; result = { detail: code === 403 ? '仅管理员可用' : '分组成本配置暂不可用' }; }
        else { result = snapshot(); if (!mode.noEtag) extra.ETag = etag(); }
      } else if (req.method === 'PUT') {
        const parts = []; for await (const part of req) parts.push(part);
        const body = JSON.parse(Buffer.concat(parts).toString('utf8'));
        writes.push({ body, ifMatch: req.headers['if-match'] });
        if (mode.failPut) { code = mode.failPut; result = { detail: '写入暂时失败' }; mode.failPut = 0; }
        else if (mode.conflict || req.headers['if-match'] !== etag()) { code = 412; result = { detail: '分组成本配置已被其他管理员修改，请重新读取后再保存' }; mode.conflict = false; }
        else {
          const entry = { ...body };
          const rest = config.allocations.filter(row => Number(row.group_id) !== Number(body.group_id));
          config.allocations = entry.fixed_cny === null && !entry.shares.length && !entry.platforms.length ? rest : [...rest, entry];
          for (const part of entry.platforms) {
            if ('annual' in part) config.subscriptions.find(row => row.platform === part.platform).annual = part.annual;
          }
          for (const allocation of config.allocations) {
            allocation.platforms = (allocation.platforms || []).map(part => {
              const { platform, percent } = part;
              return { platform, percent, ...(config.subscriptions.find(row => row.platform === platform).annual ? { annual: true } : {}) };
            });
          }
          version += 1;
          result = snapshot();
          if (!mode.noEtag) extra.ETag = etag();
        }
      }
      res.writeHead(code, { 'Content-Type': 'application/json', ...extra });
      res.end(JSON.stringify(result));
      return;
    }
    if (url.pathname === '/gc-harness') {
      res.writeHead(200, { 'Content-Type': 'text/html', 'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'" });
      res.end('<!doctype html><html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        + '<script src="/_helper/static/group-costs.js" defer></script>'
        + '<link rel="stylesheet" href="/_helper/static/group-costs.css"><link rel="stylesheet" href="/_helper/static/style.css">'
        + '</head><body><main style="max-width:52rem;margin:0 auto;padding:1rem"><section class="card" style="padding:1rem">'
        + '<div id="editor-root"></div></section><section class="card" style="padding:0;margin-top:1rem"><div id="summary-root"></div></section></main></body></html>');
      return;
    }
    if (url.pathname === '/favicon.ico') { res.writeHead(204); res.end(); return; }
    if (url.pathname.startsWith('/_helper/static/')) {
      try {
        const content = await fs.readFile(path.join(root, 'helper/static', path.basename(url.pathname)));
        res.writeHead(200, { 'Content-Type': url.pathname.endsWith('.js') ? 'text/javascript' : 'text/css' });
        res.end(content);
      } catch (_) {
        res.writeHead(404); res.end('missing');
      }
      return;
    }
    res.writeHead(404); res.end('not found');
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const origin = `http://127.0.0.1:${server.address().port}`;
  const browser = await chromium.launch({ executablePath: process.env.HELPER_CHROMIUM_PATH || '/usr/bin/chromium', headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] });
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 1000 }, locale: 'zh-CN' });
    page.on('pageerror', error => errors.push(error.message));
    page.on('console', item => { if (item.type() === 'error' && !/Failed to load resource/.test(item.text())) errors.push(item.text()); });
    page.on('response', response => { if (response.url().includes('/_helper/static/')) resources.push({ status: response.status(), url: response.url() }); });
    page.on('request', request => assert.equal(new URL(request.url()).origin, origin, 'the component never requests external origins'));
    let confirmDialogs = true;
    page.on('dialog', dialog => confirmDialogs ? dialog.accept() : dialog.dismiss());

    await page.goto(origin + '/gc-harness');
    await page.waitForFunction(() => window.helperGroupCosts?.editor && window.helperGroupCosts?.summary);
    // The host wires its own authenticated api exactly like app.js does; onSaved counts statistics refreshes.
    await page.evaluate(() => {
      const api = async (path, method = 'GET', body, options = {}) => {
        const headers = { 'Content-Type': 'application/json' };
        Object.assign(headers, options.headers || {});
        const response = await fetch(`/_helper/api/admin${path}`, { method, headers, ...(body !== undefined ? { body: JSON.stringify(body) } : {}) });
        let data = null;
        try { data = await response.json(); } catch (_) { /* handled below */ }
        if (!response.ok) throw Object.assign(new Error(typeof data?.detail === 'string' ? data.detail : `请求失败 (${response.status})`), { status: response.status });
        return options.etag ? { data, etag: response.headers.get('etag') } : data;
      };
      window.savedCount = 0;
      window.costEditor = window.helperGroupCosts.editor(document.getElementById('editor-root'), api, groupId => {
        window.savedCount += 1;
        window.savedGroup = groupId;
      }, '2');
      window.mountText = window.costEditor.root.textContent;
      window.costEditor.reload(); // A host refresh during the initial request must not start another read.
    });
    const editor = page.locator('#editor-root .helper-gc');
    const picker = editor.getByRole('combobox', { name: '选择分组' });
    await picker.waitFor();
    assert.match(await page.evaluate(() => window.mountText), /正在读取分组成本配置/);
    assert.equal(await editor.getByRole('button', { name: /^(编辑分组成本|收起)$/ }).count(), 0);
    assert.equal(await picker.inputValue(), '2', 'the editor opens on the group remembered by the host');
    assert.equal(await page.evaluate(() => window.savedCount), 0, 'mounting never reports a save');
    await picker.selectOption('1');
    assert.deepEqual(requests.map(r => r.method), ['GET'], 'mounting reads once and switching groups uses that same snapshot');

    // Names arrive as text: the malicious group and cost item render literally and inertly.
    assert.equal(await page.evaluate(() => window.__xss || 0), 0, 'no injected handler ever runs');
    assert.equal(await editor.locator('img, script, iframe').count(), 0, 'names never become elements');
    const source = editor.getByRole('combobox', { name: '成本来源' });
    assert.equal(await source.inputValue(), 'fixed');
    assert.equal(await editor.locator('.gc-share-name').count(), 0, 'only the active source is shown');
    assert((await picker.locator('option').allTextContents()).some(name => name.includes(xssText)), 'the group name survives as literal text');

    const visibility = editor.locator('.gc-visibility');
    await visibility.getByText(/所有能在「模型价格统计」查看本组的成员.*订阅成本分摊、经营数据和计算过程/).waitFor();
    assert.equal(await editor.getByRole('checkbox').count(), 0, 'no opt-in settings even on fixed fees');
    assert.equal(await editor.getByLabel(/倍率[上下]限/).count(), 0, 'a saved legacy range is not editable');
    const fixedInput = editor.getByRole('textbox', { name: '固定人民币月费' });
    assert.equal(await fixedInput.inputValue(), '300.00');
    await editor.getByText('已保存：固定 ¥300.00/月', { exact: true }).waitFor();

    // The cross-group reference excludes the edited group and lists the stale one with an unlink action.
    const reference = editor.locator('.gc-ref');
    await reference.locator('summary').click();
    const refText = await reference.textContent();
    assert(refText.includes('恶意分组') && refText.includes('Claude 团队订阅 30%'), 'other groups are shown for reference');
    assert(!refText.includes('固定 ¥300.00/月'), 'the edited group is excluded from the reference');
    assert(refText.includes('分组 #99') && !refText.includes('已下线'), 'an unnamed group stays visible without guessing its status');
    assert.equal(await reference.locator('.gc-ref-item', { hasText: '主力按量分组' }).count(), 0);

    // Editing the fixed fee and saving carries the etag; the answer re-arms the next write.
    await fixedInput.fill('450.5');
    await editor.getByRole('button', { name: '保存', exact: true }).click();
    await page.waitForFunction(() => window.savedCount === 1);
    assert.equal(writes.length, 1);
    assert.equal(await page.evaluate(() => window.savedGroup), 1, 'the save callback carries the selected group');
    assert.equal(writes[0].ifMatch, '"v1"', 'the first write carries the read version');
    assert.deepEqual(writes[0].body, { group_id: 1, fixed_cny: '450.5', shares: [], platforms: [] });
    await editor.getByText('已保存：固定 ¥450.5/月', { exact: true }).waitFor();
    // A second save without any further read must carry the new version the write answered.
    await fixedInput.fill('460');
    await editor.getByRole('button', { name: '保存', exact: true }).click();
    await page.waitForFunction(() => window.savedCount === 2);
    assert.equal(writes.at(-1).ifMatch, '"v2"', 'the answered version arms the next write');
    assert.equal(writes.at(-1).body.fixed_cny, '460');

    // The share budget excludes the current group: c1 is at 30% elsewhere, so 80% here overflows.
    await source.selectOption('template');
    const shareNames = await editor.locator('.gc-share-name').allTextContents();
    assert(shareNames.some(name => name.includes(xssText)), 'the cost item name survives as literal text');
    const c1Row = editor.locator('.gc-share', { hasText: 'Claude 团队订阅' });
    const c1Percent = c1Row.getByRole('textbox', { name: /Claude 团队订阅 在本组的占比/ });
    await c1Row.getByText('其他分组已分配 30%', { exact: true }).waitFor();
    await c1Row.getByText('本组最多 70%', { exact: true }).waitFor();
    await c1Row.getByRole('checkbox').check();
    assert.equal(await fixedInput.count(), 0, 'template and fixed fee cannot be combined');
    assert.equal(await editor.getByRole('button', { name: '保存', exact: true }).isDisabled(), true);
    await c1Percent.fill('0.123');
    await editor.getByText(/占比.*最多两位小数/).waitFor();
    await c1Percent.fill('80');
    await editor.getByText('该成本项其他分组已分配 30%，本组最多 70%', { exact: true }).waitFor();
    assert.equal(await editor.getByRole('button', { name: '保存', exact: true }).isDisabled(), true, 'an overflowing share blocks the save');
    assert.equal(writes.length, 2, 'client-side validation never writes');
    await c1Percent.fill('40');
    await page.waitForFunction(() => !document.querySelector('.gc-feedback')?.textContent.includes('最多'));
    assert.equal(await editor.getByRole('button', { name: '保存', exact: true }).isEnabled(), true);
    // Decimal-string sums, not floats: 33.33 + 33.33 elsewhere leaves exactly 33.34 here. A float
    // implementation would compute 33.339999999999996 and wrongly reject the exact boundary value.
    const invalidRow = editor.locator('.gc-invalid');
    Object.assign(config.allocations.find(row => row.group_id === 1), { fixed_cny: null, shares: [{ cost_id: 'c1', percent: '30' }, { cost_id: 'gone2', percent: '25', invalid: true }] });
    config.allocations.find(row => row.group_id === 2).shares = [{ cost_id: 'c1', percent: '33.33' }, { cost_id: 'c2', percent: '60' }];
    config.allocations.push({ group_id: 3, fixed_cny: null, shares: [{ cost_id: 'c1', percent: '33.33' }] });
    await editor.getByRole('button', { name: '重新读取配置与流水', exact: true }).click();
    await editor.getByText('其他分组已分配 66.66%', { exact: true }).waitFor();
    await invalidRow.getByText('需重新关联', { exact: true }).waitFor();
    assert((await invalidRow.locator('.gc-share-name').textContent()).includes('gone2'));
    await invalidRow.getByRole('button', { name: '解除', exact: true }).click();
    await c1Percent.fill('33.35');
    await editor.getByText('该成本项其他分组已分配 66.66%，本组最多 33.34%', { exact: true }).waitFor();
    assert.equal(await editor.getByRole('button', { name: '保存', exact: true }).isDisabled(), true, 'one hundredth over the exact budget is rejected');
    await c1Percent.fill('33.34');
    assert.equal(await editor.getByRole('button', { name: '保存', exact: true }).isEnabled(), true, 'the exact boundary passes because shares sum in decimal, not float');
    await c1Percent.fill('33.33');

    // Unlinking the invalid association drops it from the next write while everything else stays.
    assert.equal(await editor.locator('.gc-invalid').count(), 0, 'the invalid row leaves the draft');
    await editor.getByRole('button', { name: '保存', exact: true }).click();
    await page.waitForFunction(() => window.savedCount === 4); // three saves and one explicit refresh
    assert.equal(writes.at(-1).body.fixed_cny, null);
    assert.deepEqual(writes.at(-1).body.shares, [{ cost_id: 'c1', percent: '33.33' }], 'the unlinked invalid association is gone from the write');

    // A conflict keeps the draft, states it in place, and never fires onSaved; 重新读取 reloads.
    mode.conflict = true;
    const beforeConflict = writes.length;
    await c1Row.getByRole('checkbox').uncheck();
    await source.selectOption('fixed');
    await fixedInput.fill('470');
    await editor.getByRole('button', { name: '保存', exact: true }).click();
    await editor.getByText(/已被其他管理员修改/, { exact: false }).waitFor();
    assert.equal(await page.evaluate(() => window.savedCount), 4, 'a rejected write never reports success');
    assert.equal(await fixedInput.inputValue(), '470', 'the conflicting draft survives for the administrator');
    await editor.getByRole('button', { name: '重新读取配置与流水', exact: true }).click();
    await c1Percent.waitFor();
    assert.equal(await fixedInput.count(), 0, 're-reading restores the linked allocation instead of the unsaved fixed fee');
    assert.equal(await c1Percent.inputValue(), '33.33');
    assert(writes.length > beforeConflict, 'the conflicting write did reach the server once');

    // Switching groups discards a dirty draft only after confirmation; cancelling keeps it.
    await source.selectOption('fixed');
    await fixedInput.fill('499');
    confirmDialogs = false;
    const beforeCancel = requests.length;
    assert.equal(await page.evaluate(() => window.costEditor.canLeave()), false, 'a dirty draft can block navigation');
    await page.evaluate(() => window.costEditor.reload());
    await editor.getByRole('button', { name: '重新读取配置与流水' }).click();
    assert.equal(requests.length, beforeCancel, 'cancelling either kind of reload makes no request');
    await picker.selectOption('2');
    assert.equal(await picker.inputValue(), '1', 'cancelling keeps the current group');
    assert.equal(await fixedInput.inputValue(), '499', 'cancelling keeps the draft');
    confirmDialogs = true;
    await picker.selectOption('2');
    assert.equal(await source.inputValue(), 'template', 'group 2 has no fixed fee saved');
    await editor.getByText('已保存：Claude 团队订阅 33.33% +', { exact: false }).waitFor();
    assert.equal(await editor.getByRole('checkbox', { name: /向本组用户展示|同时展示本组/ }).count(), 0, 'legacy flags never restore publication controls');
    await source.selectOption('clear');
    await editor.getByRole('button', { name: '保存', exact: true }).click();
    await page.waitForFunction(() => window.savedCount === 6);
    assert.deepEqual(writes.at(-1).body, { group_id: 2, fixed_cny: null, shares: [], platforms: [] }, 'unlink supplies every cost source but no publication flags');
    assert(!config.allocations.some(row => row.group_id === 2), 'the empty write removes the allocation');
    await editor.getByText('该分组尚未分摊成本', { exact: true }).waitFor();

    // The stale group in the reference can be unlinked immediately, with confirmation, as its own write.
    assert.equal(await source.inputValue(), 'paid');
    await source.selectOption('template');
    await reference.locator('summary').click();
    // Unsaved edits of the group on screen survive the immediate write for the stale one.
    const group2C1Box = editor.locator('.gc-share', { hasText: 'Claude 团队订阅' }).locator('input[type=checkbox]');
    await group2C1Box.check();
    const staleWriteCount = writes.length;
    // A proxy can strip the PUT version; even the fallback GET must not wipe this draft.
    mode.noEtag = true;
    await reference.locator('.gc-ref-stale').getByRole('button', { name: '解除', exact: true }).click();
    await page.waitForFunction(() => window.savedCount === 7);
    mode.noEtag = false;
    assert.equal(requests.at(-1).method, 'GET');
    assert.equal(writes.length, staleWriteCount + 1);
    assert.deepEqual(writes.at(-1).body, { group_id: 99, fixed_cny: null, shares: [], platforms: [] }, 'unlinking an unknown group sends the same empty sources');
    assert(!config.allocations.some(row => row.group_id === 99));
    await reference.locator('.gc-ref-stale').waitFor({ state: 'detached' });
    assert.equal(await group2C1Box.isChecked(), true, 'the write for another group never discards unsaved edits of the group on screen');
    await group2C1Box.uncheck();

    // Host reload and retries replace the editor in place, never returning to an entry button.
    mode.failGet = 503;
    const beforeFailedGet = requests.length;
    await page.evaluate(() => window.costEditor.reload());
    await editor.getByText('分组成本配置读取失败：分组成本配置暂不可用', { exact: true }).waitFor();
    const retry = editor.getByRole('button', { name: '重试', exact: true });
    mode.failGet = 403;
    await retry.click();
    await editor.getByRole('alert').getByText(/无权读取分组成本配置.*仅管理员可用/).waitFor();
    assert.equal(await editor.getByRole('button').count(), 1, 'retry is the only action when access is denied');
    mode.failGet = 0;
    await retry.click();
    await picker.waitFor();
    assert.equal(await picker.inputValue(), '2', 'a successful retry restores the last group');
    assert.deepEqual(requests.slice(beforeFailedGet).map(r => r.method), ['GET', 'GET', 'GET'], 'one request per reload or retry');
    confirmDialogs = false;
    assert.equal(await page.evaluate(() => window.costEditor.canLeave()), true, 'a reloaded draft is clean');
    confirmDialogs = true;

    // Without a version header the configuration is read-only: the save is blocked and explained.
    mode.noEtag = true;
    await editor.getByRole('button', { name: '重新读取配置与流水', exact: true }).click();
    await editor.getByText('缺少配置版本号，无法保存；请重新读取。', { exact: true }).waitFor();
    assert.equal(await editor.getByRole('button', { name: '保存', exact: true }).isDisabled(), true);
    mode.noEtag = false;
    await editor.getByRole('button', { name: '重新读取配置与流水', exact: true }).click();
    await editor.getByText('请选择要分摊的订阅平台。', { exact: true }).waitFor();
    assert.equal(await editor.getByRole('button', { name: '保存', exact: true }).isEnabled(), false, 'empty paid monitors need a platform');
    assert.equal(await editor.locator('.gc-feedback').evaluate(node => getComputedStyle(node).fontSize), '12px');
    const items = config.items;
    config.items = [];
    await page.evaluate(() => window.costEditor.reload());
    await source.selectOption('template');
    await editor.getByText('暂无可选的月费预算，请改用其他成本来源。').waitFor();
    assert(await editor.getByRole('button', { name: '保存', exact: true }).isDisabled());
    config.items = items;
    await page.evaluate(() => window.costEditor.reload());

    // Paid receipts use the same visibility rule as fixed fees and templates.
    const save = editor.getByRole('button', { name: '保存', exact: true });
    assert(await visibility.isVisible());
    await source.selectOption('paid');
    assert.equal(await source.locator('option:checked').textContent(), '官方订阅原价（按流水）');
    await editor.getByText(/美元按记账时的汇率换算，不用折扣后金额/).waitFor();
    const glm = editor.getByRole('checkbox', { name: /智谱 GLM/ });
    const glmAnnual = editor.getByRole('switch', { name: '智谱 GLM 年付' });
    const glmPercent = editor.getByRole('textbox', { name: /智谱 GLM 在本组/ });
    assert.equal(await glm.isChecked(), false);
    assert(await glmAnnual.isEnabled(), 'September GLM payment: annual toggle must be usable before selecting the platform');
    await editor.getByText('近 30 天无付款，近一年 1 笔，原价合计 ¥1200.00，可直接开启年付').waitFor();
    const beforeGLM = writes.length;
    await glmAnnual.click();
    assert(await glm.isChecked() && await glmPercent.isEnabled());
    assert.equal(await glmPercent.inputValue(), '100');
    await editor.getByText('本组折合月费：¥100.00').waitFor();
    assert.equal(writes.length, beforeGLM, 'switching only edits the local draft');
    await glmPercent.fill('60');
    await editor.getByText('本组折合月费：¥60.00').waitFor();
    mode.failPut = 403;
    await save.click();
    await editor.getByText(/无法保存，请核对管理权限和分组状态/).waitFor();
    assert.equal(await glmPercent.inputValue(), '60', 'a rejected save keeps the draft');
    await save.click();
    await editor.getByText('已保存：智谱 GLM 年付折月 60%').waitFor();
    assert.deepEqual(writes.at(-1).body.platforms, [{ platform: 'zhipu', percent: '60', annual: true }]);
    await editor.getByRole('button', { name: '重新读取配置与流水' }).click();
    await editor.getByText('本组折合月费：¥60.00').waitFor();
    assert(await glmAnnual.isChecked());
    await picker.selectOption('1'); await source.selectOption('paid');
    assert(await glmAnnual.isChecked(), 'group 1 inherits the annual cycle from group 2');
    assert.equal(await glm.isChecked(), false, 'a shared annual cycle does not link the current group');
    await editor.getByText('平台已设年付，勾选后参与本组分摊').waitFor();
    await glm.check();
    assert.equal(await glmPercent.inputValue(), '40', 'new allocations default to the remaining share');
    await editor.getByText('本组折合月费：¥40.00').waitFor();
    await picker.selectOption('2');
    await glmAnnual.uncheck();
    await editor.getByText(/智谱 GLM 暂无付款记录/).waitFor();
    await glm.uncheck();
    await editor.getByText('¥300.00 · 2 笔', { exact: true }).waitFor();
    await editor.getByRole('checkbox', { name: /OpenAI/ }).check();
    await editor.getByRole('textbox', { name: /OpenAI 在本组/ }).fill('60');
    await editor.getByText('本组折合月费：¥180.00').waitFor();
    await editor.getByText('添加暂无付款记录的平台').click();
    const gemini = editor.getByRole('checkbox', { name: /Gemini/ });
    const geminiAnnual = editor.getByRole('switch', { name: 'Gemini 年付' });
    assert(await geminiAnnual.isDisabled(), 'no receipt or selection: do not link a platform implicitly');
    await gemini.check();
    assert(await geminiAnnual.isEnabled(), 'explicit selection still permits setting up a future annual subscription');
    await editor.getByText(/Gemini 暂无付款记录/).waitFor();
    await gemini.uncheck();
    assert(await save.isEnabled());
    await save.click();
    await editor.getByText('已保存：OpenAI 月付原价 60%').waitFor();
    assert.deepEqual(writes.at(-1).body, { group_id: 2, fixed_cny: null, shares: [], platforms: [{ platform: 'openai', percent: '60' }] });
    config.subscriptions[0].paid_cny = '333.33';
    await editor.getByRole('button', { name: '重新读取配置与流水' }).click();
    await editor.getByText('本组折合月费：¥199.998').waitFor();
    await picker.selectOption('1');
    await source.selectOption('paid');
    await editor.getByRole('checkbox', { name: /OpenAI/ }).check();
    assert.equal(await editor.getByRole('textbox', { name: /OpenAI 在本组/ }).inputValue(), '40');
    await editor.getByRole('textbox', { name: /OpenAI 在本组/ }).fill('41');
    await editor.getByText('该平台其他分组已分配 60%，本组最多 40%').waitFor();
    assert.equal(await save.isDisabled(), true);
    await editor.getByRole('textbox', { name: /OpenAI 在本组/ }).fill('40');
    const annual = editor.getByRole('switch', { name: 'OpenAI 年付' });
    await annual.check();
    await editor.getByText('¥1200.00 · 3 笔 ÷ 12 ≈ ¥100.00/月').waitFor();
    await editor.getByText('本组折合月费：¥40.00').waitFor();
    const beforeAnnual = writes.length;
    confirmDialogs = false;
    await save.click();
    assert.equal(writes.length, beforeAnnual, 'a shared cycle change requires confirmation');
    confirmDialogs = true;
    await save.click();
    await editor.getByText('已保存：OpenAI 年付折月 40%').waitFor();
    assert.deepEqual(writes.at(-1).body.platforms, [{ platform: 'openai', percent: '40', annual: true }]);
    await picker.selectOption('2');
    assert(await annual.isChecked());
    await editor.getByText('本组折合月费：¥60.00').waitFor();
    await annual.uncheck();
    await editor.getByText('本组折合月费：¥199.998').waitFor();
    await save.click();
    await editor.getByText('已保存：OpenAI 月付原价 60%').waitFor();
    assert.equal(writes.at(-1).body.platforms[0].annual, false);
    // A payment older than 30 days is discoverable, with exact annual amortization.
    const kimi = editor.getByRole('checkbox', { name: /Kimi/ });
    const kimiAnnual = editor.getByRole('switch', { name: 'Kimi 年付' });
    assert(await kimiAnnual.isEnabled());
    await kimiAnnual.check();
    assert(await kimi.isChecked());
    await kimi.uncheck(); await kimi.check();
    assert(await kimiAnnual.isChecked(), 'temporary deselection keeps the unsaved annual cycle');
    await editor.getByText('本组折合月费：¥283.33133333').waitFor();
    await kimi.uncheck();
    await annual.check(); await save.click();
    await editor.getByText('已保存：OpenAI 年付折月 60%').waitFor();
    await picker.selectOption('3'); await source.selectOption('paid');
    assert(await annual.isDisabled(), 'the two linked groups have allocated 100%');
    await editor.getByText('请先调低其他分组的占比').waitFor();
    await picker.selectOption('2');

    // No groups at all: the editor explains itself and still offers the stale-allocation reference.
    const savedConfig = snapshot();
    config.groups = [];
    config.allocations.push({ group_id: 98, fixed_cny: null, shares: [{ cost_id: 'c2', percent: '10' }] });
    await editor.getByRole('button', { name: '重新读取配置与流水', exact: true }).click();
    await editor.getByText('暂无可用于价格统计的公开按量分组。', { exact: true }).waitFor();
    assert.equal(await editor.getByRole('button', { name: '保存', exact: true }).count(), 0);
    assert((await editor.textContent()).includes('仍有历史分摊记录'), 'stale allocations stay reachable without groups');
    mode.noEtag = true;
    await page.evaluate(() => window.costEditor.reload());
    await editor.getByText('缺少配置版本号，无法保存；请重新读取。', { exact: true }).waitFor();
    assert(await editor.locator('.gc-ref-stale .gc-unlink').first().isDisabled(), 'missing ETag also blocks historical unlinks');
    mode.noEtag = false;
    await page.evaluate(() => window.costEditor.reload());
    // A failed unlink of a stale allocation is stated even though no draft exists at all. Without
    // groups the reference renders without its collapsible details wrapper.
    mode.failPut = 409;
    await editor.locator('.gc-ref-stale').first().getByRole('button', { name: '解除', exact: true }).click();
    await editor.getByText('保存失败：写入暂时失败', { exact: true }).waitFor();
    config = savedConfig;
    await editor.getByRole('button', { name: '重新读取配置与流水', exact: true }).click();
    await picker.waitFor();

    // Operating costs are automatic: only the base is edited or sent to the API.
    const overhead = { categories: [
      { category: 'servers', name: '服务器', amount_cny: '19.50', entries: 2 },
      { category: 'fees', name: '手续费', amount_cny: '0.50', entries: 1 },
    ], total_cny: '20.00', group_count: 3, share_cny: '6.66666667' };
    const reload = editor.getByRole('button', { name: '重新读取配置与流水' });
    const preview = editor.locator('.gc-overhead');
    const previewTotal = preview.locator('.gc-expense-total span:last-child');
    const groups = config.groups;
    config.groups = [];
    config.overhead = { ...overhead, group_count: 0, share_cny: null };
    await reload.click();
    await preview.getByText('暂无可分摊的公开按量分组。').waitFor();
    assert.match(await preview.textContent(), /运维费合计¥20.00/);
    assert.equal(await previewTotal.textContent(), '—');
    config.groups = groups;
    config.overhead = overhead;
    config.subscriptions.find(row => row.platform === 'kimi').annual_paid_cny = '200.00';
    await reload.click();
    await picker.waitFor();
    await picker.selectOption('2');
    await source.selectOption('fixed');
    await fixedInput.fill('300');
    assert.equal(await previewTotal.textContent(), '¥300.00 + ¥6.66666667 ≈ ¥306.66666667');
    await fixedInput.fill('');
    assert.equal(await previewTotal.textContent(), '—', 'invalid drafts do not keep a previous total');
    await source.selectOption('template');
    await group2C1Box.check();
    await c1Percent.fill('25');
    assert.equal(await previewTotal.textContent(), '¥125.00 + ¥6.66666667 ≈ ¥131.66666667');
    await source.selectOption('clear');
    assert.equal(await previewTotal.textContent(), '—');
    assert.match(await editor.locator('.gc-feedback').textContent(), /运维份额仍按全站公开按量分组平摊/);
    await save.click();
    await editor.getByText('该分组尚未配置基础月费', { exact: true }).waitFor();
    assert.equal(await previewTotal.textContent(), '—');
    await editor.getByText('添加暂无付款记录的平台').click();
    await gemini.check();
    assert.match(await preview.textContent(), /基础月费未确定/);
    assert.equal(await previewTotal.textContent(), '—');
    await gemini.uncheck();
    await kimiAnnual.check();
    const exactTotal = '¥16.66666667 + ¥6.66666667 ≈ ¥23.33333333';
    assert.equal(await previewTotal.textContent(), exactTotal, 'sum the original fractions, not the two rounded shares');
    await save.click();
    await editor.getByText('已保存：Kimi 年付折月 100% · 含运维总月费 ¥23.33333333').waitFor();
    assert.deepEqual(writes.at(-1).body, { group_id: 2, fixed_cny: null, shares: [], platforms: [{ platform: 'kimi', percent: '100', annual: true }] });
    await editor.getByRole('textbox', { name: /Kimi 在本组/ }).fill('50');
    assert.equal(await previewTotal.textContent(), '¥8.33333333 + ¥6.66666667 ≈ ¥15.00');
    assert.match(await editor.locator('.gc-status').textContent(), /含运维总月费 ¥23.33333333/, 'a draft never changes the saved figure');
    delete config.overhead;
    await reload.click();
    await preview.waitFor({ state: 'detached' });
    await editor.getByText('本组折合月费：¥16.66666667').waitFor();
    config.overhead = overhead;
    await reload.click();
    await preview.waitFor();
    assert.equal(await previewTotal.textContent(), exactTotal);

    // The shared break-even summary renders figures, reasons and derivations without any request.
    const beforeSummary = requests.length;
    assert(writes.every(({ body }) => Array.isArray(body.platforms) && Array.isArray(body.shares) && 'fixed_cny' in body
      && !('public_meter' in body) && !('public_details' in body)), 'every write identifies all cost sources and omits the old flags');
    const renderSummary = data => page.evaluate(data => {
      document.getElementById('summary-root').replaceChildren(window.helperGroupCosts.summary(data));
    }, data);
    const estimate = { monthly_cny: '300.00', standard_credits: '6000', actual_credits: '7200', actual_cny: '720.00', credits_per_cny: '10',
      effective_multiplier: '1.20', break_even_multiplier: '0.5', suggested_multiplier: '0.5', status: 'profit', fee_comparison: '>',
      difference_cny: '420.00', coverage_percent: '240.00', reason: '' };
    await renderSummary(estimate);
    const summaryPanel = page.locator('.helper-gc-summary');
    const heading = summaryPanel.locator('.gc-headline');
    const grid = summaryPanel.locator('.gc-sum-grid');
    const statusLabel = summaryPanel.locator('.gc-status-label');
    const summaryText = await summaryPanel.textContent();
    for (const expected of ['这个分组设置什么倍率才能回本？', '近 30 天平均收费倍率', '1.20×', '¥300.00/月', '全组用量（乘倍率前）', '6,000 额度', '折算差额', '+¥420.00', '月费覆盖率', '240.00%']) {
      assert(summaryText.includes(expected), `summary mentions ${expected}`);
    }
    assert.match(await summaryPanel.innerText(), /全组实际扣费（乘倍率后，含未比价模型）：7,200 额度 ÷ 10 额度\/元 ≈ ¥720\.00/);
    assert.equal(await summaryPanel.locator('.gc-sum-detail p').first().isVisible(), false, 'the derivation stays collapsed');
    await summaryPanel.locator('.gc-sum-detail summary').click();
    const derivation = await summaryPanel.locator('.gc-sum-detail').textContent();
    assert(derivation.includes('300.00 × 10') && derivation.includes('6000') && derivation.includes('7200'), 'both equations substitute the actual figures');
    assert(await summaryPanel.locator('math mfrac').count() >= 4, 'both original equations still have symbolic and substituted fractions');
    for (const formula of ['300.00 × 10 ÷ 6000 按 0.001 向上取整，得到 0.5×', '¥720.00 − ¥300.00 ≈ +¥420.00',
      '¥720.00 ÷ ¥300.00 × 100% ≈ 240.00%', '¥0 ≤ 差额 ≤ ¥300.00 ÷ 30', '差额 > ¥300.00 ÷ 30', '本组差额 +¥420.00，在盈利啦']) {
      assert(derivation.includes(formula), `derivation substitutes ${formula}`);
    }
    assert.deepEqual(await summaryPanel.locator('math mfrac').nth(3).locator('mtext').allTextContents(), ['7200', '6000']);
    await renderSummary({ ...estimate, standard_credits: '10000.12345678', actual_credits: '12000.14814814', actual_cny: '1200.01481481' });
    assert.match(await summaryPanel.innerText(), /10,000\.12 额度/);
    assert.match(await summaryPanel.innerText(), /12,000\.15 额度 ÷ 10 额度\/元 ≈ ¥1,200\.01/);
    await summaryPanel.locator('.gc-sum-detail summary').click();
    assert.match(await summaryPanel.innerText(), /12000\.14814814 额度 ÷ 10 额度\/元 ≈ ¥1200\.01481481/);
    const deduction = summaryPanel.locator('.gc-deduction');
    const paidGroup = { ...estimate, source: 'paid', monthly_cny: '5151.00', actual_credits: '68765.26', actual_cny: '6876.526', fee_comparison: '>' };
    await renderSummary(paidGroup);
    assert.match(await deduction.textContent(), /68,765\.26 额度 ÷ 10 额度\/元 ≈ ¥6,876\.53 > 本组折合月费 ¥5151\.00$/);
    await renderSummary({ ...paidGroup, fee_comparison: '<', actual_credits: '51509.99', actual_cny: '5150.999' });
    assert.match(await deduction.textContent(), /¥5150\.999 < 本组折合月费 ¥5151\.00$/);
    await renderSummary({ ...paidGroup, actual_credits: '51510', actual_cny: '5151.00', fee_comparison: '=' });
    assert.match(await deduction.textContent(), /¥5151\.00 = 本组折合月费 ¥5151\.00$/);
    await renderSummary({ ...paidGroup, source: 'template' });
    assert.match(await deduction.textContent(), /> 月费预算 ¥5151\.00$/);
    for (const field of ['monthly_cny', 'actual_cny', 'credits_per_cny', 'fee_comparison']) {
      await renderSummary({ ...paidGroup, [field]: null });
      assert.doesNotMatch(await deduction.textContent(), /本组折合月费/);
    }
    // Zero is a figure, null is missing; neither a missing fee nor missing usage implies a loss.
    await renderSummary({ monthly_cny: null, standard_credits: null, effective_multiplier: '0', break_even_multiplier: null,
      suggested_multiplier: null, status: null, difference_cny: null, coverage_percent: null, reason: `${xssText}未配置分组月费` });
    await grid.getByText('0×', { exact: true }).waitFor();
    assert((await heading.textContent()).includes('—'));
    assert.equal(await statusLabel.count(), 0);
    assert((await summaryPanel.textContent()).includes('未配置分组月费'), 'the server reason is shown');
    assert.equal(await summaryPanel.locator('img, script').count(), 0, 'the reason never becomes markup');
    assert.equal(await page.evaluate(() => window.__xss || 0), 0);
    await renderSummary(undefined);
    assert.equal(await statusLabel.count(), 0);
    assert((await grid.locator('dd').allTextContents()).every(value => value === '—'), 'missing figures are not displayed as zero');

    // The theoretical rate can display 0.5 even when the unrounded rate is just
    // above 0.5. Likewise the status must not be inferred from a rounded percent.
    const boundary = { ...estimate, standard_credits: '5999.999', actual_credits: '3100', actual_cny: '310.00',
      suggested_multiplier: '0.501', status: 'balanced', effective_multiplier: '0.516667', difference_cny: '10.00', coverage_percent: '103.33' };
    for (const [projection, label, difference] of [
      [boundary, '刚刚保本', '+¥10.00'],
      [{ ...boundary, status: 'profit', actual_credits: '3100.00001', actual_cny: '310.000001', difference_cny: '10.000001' }, '在盈利啦', '+¥10.000001'],
      [{ ...boundary, status: 'loss', actual_credits: '2999.99999', actual_cny: '299.999999', effective_multiplier: '0.5',
        fee_comparison: '<', difference_cny: '-0.000001', coverage_percent: '99.99999967' }, '在亏钱啦', '−¥0.000001'],
    ]) {
      await renderSummary(projection);
      assert.match(await heading.innerText(), /建议设置\s*0\.501×/);
      assert((await statusLabel.innerText()).includes(label));
      assert.deepEqual((await grid.locator('dd').allTextContents()).slice(2, 4), [difference, `${projection.coverage_percent}%`]);
      const process = await summaryPanel.locator('.gc-sum-detail').textContent();
      assert(process.includes('理论回本倍率约为 0.5×') && process.includes('300.00 × 10 ÷ 5999.999 按 0.001 向上取整，得到 0.501×'));
      assert(process.includes(`本组差额 ${difference}，${label}`));
    }
    await renderSummary({ ...estimate, suggested_multiplier: null });
    assert.match(await heading.innerText(), /超出可设置范围/);

    await picker.selectOption('2');
    const yearly = { name: 'OpenAI', platform: 'openai', annual: true, entries: 3, paid_cny: '1200.00', monthly_cny: '100.00',
      allocations: [{ group_id: 1, group_name: xssText, current: false, percent: '40', amount_cny: '40.00' },
        { group_id: 2, group_name: '主力组', current: true, percent: '60', amount_cny: '60.00' }] };
    const monthly = { name: 'Gemini', platform: 'gemini', annual: false, entries: 2, paid_cny: '400.00', monthly_cny: '400.00',
      allocations: [{ group_id: 2, group_name: '主力组', current: true, percent: '60', amount_cny: '240.00' },
        { group_id: 77, group_name: null, current: false, percent: '40', amount_cny: '160.00' }] };
    const combined = { ...estimate, source: 'paid', cost_breakdown: [yearly, monthly] };
    const breakdown = summaryPanel.locator('.gc-cost-breakdown');
    for (const [usage, rate] of [['100.00', '0.5'], ['99.999999999', '0.501']]) {
      await renderSummary({ ...combined, monthly_cny: '16.66666667', credits_per_cny: '3', standard_credits: usage,
        suggested_multiplier: rate, actual_credits: '50.00', actual_cny: '16.66666667', fee_comparison: '=',
        difference_cny: '0.00', coverage_percent: '100.00', status: 'balanced', effective_multiplier: '0.5',
        cost_breakdown: [{ ...yearly, paid_cny: '200.00', monthly_cny: '16.66666667', entries: 1,
          allocations: [{ ...yearly.allocations[1], percent: '100', amount_cny: '16.66666667' }] }] });
      const details = await summaryPanel.locator('.gc-sum-detail').textContent();
      assert(details.includes(`(200.00 ÷ 12 × 100%) × 3 ÷ ${usage} 按 0.001 向上取整，得到 ${rate}×`));
      assert(!details.includes('将 16.66666667 × 3'), 'the ceiling must not use the rounded monthly amount');
    }
    await renderSummary({ ...combined, cost_breakdown: [{ ...yearly, allocations: [yearly.allocations[0]] }, monthly] });
    assert.match(await heading.innerText(), /建议设置\s*0\.5×/);
    assert.match(await summaryPanel.locator('.gc-sum-detail').textContent(), /分摊明细不完整，无法列出取整算式/);
    await renderSummary(combined);
    assert(await breakdown.getByText('订阅成本分摊', { exact: true }).isVisible(), 'the allocation is visible without opening the derivation');
    await breakdown.getByText(/3 笔，原价合计 ¥1200.00 ÷ 12 ≈ ¥100.00/).waitFor();
    await breakdown.getByText(/记账时的汇率，不计折扣/).waitFor();
    const shares = await breakdown.locator('li').allTextContents();
    assert.deepEqual(shares, ['主力组本组¥100.00 × 60% ≈ ¥60.00', `${xssText}¥100.00 × 40% ≈ ¥40.00`,
      '主力组本组¥400.00 × 60% ≈ ¥240.00', '分组 #77¥400.00 × 40% ≈ ¥160.00']);
    assert.equal(await breakdown.locator('img').count(), 0);
    assert.equal(await breakdown.locator('.gc-cost-total span').textContent(), '¥60.00 + ¥240.00 ≈ ¥300.00');
    assert.deepEqual(await breakdown.locator('.gc-cost-current span:last-child').allTextContents(), ['¥60.00', '¥240.00']);
    await summaryPanel.locator('.gc-sum-detail summary').click();
    assert((await summaryPanel.locator('.gc-equation').nth(1).textContent()).includes('300.00 × 10'));
    const expenses = summaryPanel.locator('.gc-overhead');
    const overall = expenses.locator('.gc-expense-total span:last-child');
    const shared = { ...combined, overhead, base_monthly_cny: '16.66666667', monthly_cny: '23.33333333',
      credits_per_cny: '9', standard_credits: '420.00', actual_credits: '210.00', actual_cny: '23.33333333',
      fee_comparison: '=', difference_cny: '0.00', coverage_percent: '100.00', status: 'balanced', effective_multiplier: '0.5',
      cost_breakdown: [{ ...yearly, name: 'Kimi', platform: 'kimi', paid_cny: '200.00', monthly_cny: '16.66666667', entries: 1,
        allocations: [{ ...yearly.allocations[1], percent: '100', amount_cny: '16.66666667' }] }] };
    for (const [usage, rate] of [['420.00', '0.5'], ['419.999999999', '0.501']]) {
      await renderSummary({ ...shared, standard_credits: usage, suggested_multiplier: rate });
      const details = await summaryPanel.locator('.gc-sum-detail').textContent();
      assert(details.includes(`(200.00 ÷ 12 × 100% + 20.00 ÷ 3) × 9 ÷ ${usage} 按 0.001 向上取整，得到 ${rate}×`));
      assert.equal(await summaryPanel.locator('math mfrac').nth(1).locator('mtext').first().textContent(), '(200.00 ÷ 12 × 100% + 20.00 ÷ 3) × 9');
      assert.equal(await overall.textContent(), exactTotal);
      assert.equal(await breakdown.locator('.gc-cost-total').textContent(), '本组订阅小计¥16.66666667');
      assert.match(await deduction.textContent(), /= 本组总月费 ¥23.33333333/);
      for (const label of ['服务器 · 2 笔¥19.50', '手续费 · 1 笔¥0.50', '运维费合计¥20.00', '全站公开按量分组：3 个', '¥20.00 ÷ 3 ≈ ¥6.66666667']) {
        assert((await expenses.textContent()).includes(label), `operating cost details include ${label}`);
      }
    }
    for (const source of ['fixed', 'template']) {
      await renderSummary({ ...estimate, source, overhead: { ...overhead, group_count: 4, share_cny: '5.00' }, base_monthly_cny: '295.00' });
      assert.equal(await overall.textContent(), '¥295.00 + ¥5.00 ≈ ¥300.00');
      assert((await summaryPanel.locator('.gc-sum-detail').textContent()).includes('(295.00 + 20.00 ÷ 4) × 10 ÷ 6000 按 0.001 向上取整，得到 0.5×'));
    }
    await renderSummary({ overhead, base_monthly_cny: null, monthly_cny: null, reason: '未配置该分组的月费' });
    assert.equal(await overall.textContent(), '—');
    assert.equal(await statusLabel.count(), 0);
    assert.match(await expenses.innerText(), /¥20.00 ÷ 3 ≈ ¥6.66666667/);
    await renderSummary({ source: 'paid', cost_breakdown: combined.cost_breakdown, base_monthly_cny: '300.00', monthly_cny: null,
      overhead: { ...overhead, group_count: null, share_cny: null }, reason: '无法确认全站公开按量分组或本组资格，无法分摊运维费用' });
    assert.equal(await overall.textContent(), '—');
    assert.match(await breakdown.locator('.gc-cost-total').textContent(), /¥300.00/);
    assert.doesNotMatch(await summaryPanel.textContent(), /undefined|null|状态判断：|按 0.001 向上取整/);
    await renderSummary(shared);
    await summaryPanel.locator('.gc-sum-detail summary').click();
    await page.screenshot({ path: path.join(directory, 'group-costs-light.png'), fullPage: true });
    assert.equal(requests.length, beforeSummary, 'the summary never reads anything');

    // Dark mode recolors the component and a phone width never overflows the page. Large
    // stylesheets in this chromium invalidate lazily, so the recolor assertions poll instead of
    // reading the computed style once.
    const shareColor = () => page.evaluate(() => {
      const node = document.querySelector('.gc-share-name');
      return node ? getComputedStyle(node).color : '';
    });
    const light = await shareColor();
    await page.evaluate(() => document.documentElement.classList.add('dark'));
    await page.waitForFunction(before => {
      const node = document.querySelector('.gc-share-name');
      return node && getComputedStyle(node).color !== before;
    }, light, { timeout: 10000 });
    const dark = await shareColor();
    assert(light && dark && light !== dark, `dark mode recolors the editor (${light} → ${dark})`);
    // Theme transitions may be replaced (which rejects the old Animation.finished).
    // Wait for the actual card background to settle before capturing phone layouts.
    await page.waitForFunction(() => !document.querySelector('.card').getAnimations().some(a => a.playState === 'running'));
    for (const width of [390, 320]) {
      await page.setViewportSize({ width, height: 844 });
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `the editor never overflows ${width}px`);
      const fits = await page.locator('.gc-overhead, .gc-expense-row').evaluateAll(nodes => nodes.every(node => {
        const { left, right } = node.getBoundingClientRect();
        return left >= 0 && right <= innerWidth && node.scrollWidth <= node.clientWidth + 1;
      }));
      assert(fits, `operating cost rows fit at ${width}px`);
      await page.screenshot({ path: path.join(directory, width === 320 ? 'group-costs-mobile.png' : 'group-costs-390.png'), fullPage: true });
    }
    // Missing inputs disable only dependent calculations, not the whole summary.
    const unpriced = { ...combined, suggested_multiplier: null, break_even_multiplier: null, status: null,
      fee_comparison: null, difference_cny: null, coverage_percent: null };
    await renderSummary({ ...unpriced, credits_per_cny: null, actual_cny: null, reason: '未设置每元额度换算基准' });
    assert(await breakdown.isVisible() && (await breakdown.innerText()).includes('¥300.00'));
    assert.match(await summaryPanel.innerText(), /未设置每元额度换算基准/);
    assert.equal(await summaryPanel.locator('math mfrac').count(), 2, 'the average survives a missing conversion basis');
    const substituted = summaryPanel.locator('math').last();
    assert.deepEqual(await substituted.locator('mfrac mtext').allTextContents(), ['7200', '6000']);
    assert.equal(await substituted.locator('mtext').last().textContent(), '1.20×');
    assert.doesNotMatch(await summaryPanel.textContent(), /全组折算：|状态判断：|超出可设置范围|undefined|null/);
    await renderSummary({ ...unpriced, monthly_cny: null, reason: 'Gemini 暂无有效的官方订阅付款记录，无法估算',
      cost_breakdown: [yearly, { ...monthly, paid_cny: null, entries: 0, monthly_cny: null,
        allocations: monthly.allocations.map(share => ({ ...share, amount_cny: null })) }] });
    assert.match(await breakdown.innerText(), /暂无付款记录，不按零元计算/);
    assert.match(await breakdown.innerText(), /¥100.00 × 60% ≈ ¥60.00/);
    assert.equal(await breakdown.locator('.gc-cost-total span').textContent(), '—');
    assert.doesNotMatch(await summaryPanel.textContent(), /¥0|undefined|null|状态判断：/);
    assert.match(await summaryPanel.locator('.gc-sum-detail').textContent(), /7200 额度 ÷ 10 额度\/元 ≈ ¥720\.00/);
    await renderSummary(combined);
    await summaryPanel.locator('.gc-sum-detail summary').click();
    for (const width of [320, 390]) {
      await page.setViewportSize({ width, height: 844 });
      const fits = await summaryPanel.evaluate(panel => [panel, ...panel.querySelectorAll('.gc-headline dd, .gc-sum-grid dd, .gc-cost-platform, .gc-cost-total, .gc-cost-platform li')].every(node => {
        const { left, right } = node.getBoundingClientRect();
        return left >= 0 && right <= innerWidth && node.scrollWidth <= node.clientWidth + 1;
      }));
      assert(fits, `recommendation, business figures and allocations fit at ${width}px`);
    }
    await page.setViewportSize({ width: 1280, height: 1000 });
    await page.waitForTimeout(400);
    await page.screenshot({ path: path.join(directory, 'group-costs-dark.png'), fullPage: true });

    assert.equal(errors.length, 0, `no page errors: ${errors.join(' | ')}`);
    assert(resources.every(resource => resource.status === 200), `every static resource resolves: ${JSON.stringify(resources.filter(r => r.status !== 200))}`);
    console.log(`group_costs.cjs: all assertions passed (screenshots in ${directory})`);
  } finally {
    await browser.close();
    server.close();
  }
})().catch(error => {
  console.error('group_costs.cjs FAILED:', error);
  process.exit(1);
});
