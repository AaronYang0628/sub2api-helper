/* Offline native fingerprint panel and v0.2.33 DataTable controlled-selection regression. */
'use strict';
const assert = require('node:assert/strict');

module.exports = async function run({ page, origin, calls, resourceReads, fingerprint, dialog, close, schedules, directory }) {
  const frames = () => page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  const row = id => page.locator(`tr[data-row-id="${id}"]`);
  const bar = page.locator('.helper-fp-bar'), toggle = bar.getByRole('button');
  const panel = dialog.locator('.helper-native-fingerprint');
  const click = text => panel.getByRole('button', { name: text, exact: true }).click();
  const path = '/_helper/api/accounts/1/fingerprint';
  const start = calls.length, before = resourceReads.length;
  const operations = () => calls.slice(start).filter(c => c.path.startsWith(path)).map(c => [c.method, c.path.slice(path.length), c.body]);
  const resource = { ready: true, group_name: 'Gemini 分组', key_name: '密钥 1', group_id: 4, key_id: 2, stage: 'ready' };
  fingerprint.items = [{ account_id: 1, group_id: 4, key_id: null, group_name: resource.group_name }];
  const mismatch = { at: '2026-12-31T05:40:00Z', status: 'failed', manual: true, prediction: 'gpt-5.6-luna', probability: 0.99974487, message: '模型指纹不符' };
  const models = [{ id: 'gpt-6.3-astra', supported: true }, { id: 'gpt-5.6-luna', supported: true }, { id: 'alias', supported: false }];
  // Start with a legacy configuration and result, without recorded policy fields.
  let state = { enabled: false, model: '', api: 'responses', method: 'text', interval_minutes: 30,
    isolated: false, running: false, last: null, next_at: null, resource: null };
  let preview, count = 0, items = models, paused, refusal, resourceIssue = false, failRepair = false;
  const mark = id => row(id).locator('.helper-native-plan-fingerprint');
  const action = id => row(id).locator('[data-helper-native-action="accounts"]');
  const alarm = row(1).locator('.helper-native-plan-alarm');
  const tip = page.locator('.helper-native-plan-tip');
  let second = null;
  fingerprint.mark = id => {
    if (id === 2) return second;
    if (id !== 1 || (!state.enabled && !state.isolated)) return null;
    const { enabled, isolated, stop_unconfirmed, running } = state;
    return { enabled, isolated, stop_unconfirmed: !!stop_unconfirmed, running, skipped: !!state.last_skip };
  };
  fingerprint.reply = ({ path: url, body }, send) => {
    if (refusal && url === path + refusal.operation) {
      const { status = 429, detail, retry = '3' } = refusal;
      return send(status, { detail }, { 'Retry-After': retry });
    }
    if (paused && url === path + paused.operation) {
      const { reason, until } = paused;
      return send(409, { detail: { code: 'dispatch_paused', reason, until, message: `${reason}，本次未发起指纹检测。` } });
    }
    switch (url.slice(path.length)) {
      case '/models': return items ? send(200, { items }) : send(502, { detail: '模拟模型读取失败' });
      case '':
        if (state.running) {
          const last = { ...mismatch, model: preview.model };
          if (state.enabled) Object.assign(last, { strategy: preview.strategy, threshold: preview.threshold });
          state = { ...state, running: false, last };
        }
        break;
      case '/resources/check':
        return send(200, { ok: false, action: 'activate', message: '原测试组唯一的专用 Key 已停用。' });
      case '/resources/preview':
        return send(200, { token: 'repair-preview', action: 'activate', message: '仅启用原专用 Key，不发起试测。' });
      case '/resources/confirm':
        if (failRepair) return send(502, { detail: '结果未知' });
        resourceIssue = false;
        break;
      case '/preview':
        if (resourceIssue) return send(409, { detail: { code: 'resource_issue', message: '专用 Key #2 已停用，请检查测试资源。' } });
        preview = body;
        return send(200, { token: `one-use-${++count}`, original_groups: [3, 5], group_name: resource.group_name,
          key_name: resource.key_name, ready: !!state.resource, requests: body.method === 'double' ? 6 : 3 });
      case '/confirm':
        if (body.token !== `one-use-${count}`) return send(409, { detail: '预览已失效' });
        if (preview.action === 'test') state = { ...state, resource, running: true };
        else state = { ...state, ...preview, enabled: true, resource, streak: 0, next_at: '2027-01-01T10:30:00Z' };
        break;
      case '/disable': state = { ...state, enabled: false, streak: 0, next_at: null }; break;
      case '/release': state = { ...state, isolated: false, streak: 0 }; break;
      default: return send(404, { detail: '未知操作' });
    }
    send(200, state);
  };
  schedules.set(1, { mode: 'rule', schedule_id: 10 });
  await page.goto(origin + '/admin/accounts');
  const open = async () => { await row(1).locator('[data-helper-native-action="accounts"]').click(); await panel.waitFor(); };
  await open();
  assert.equal(await panel.evaluate(n => n.open), false);
  assert.deepEqual(operations(), [], 'opening a schedule does not load or run a fingerprint test');
  await panel.locator('summary').click();
  const picker = panel.getByRole('combobox', { name: '请求模型' });
  const trial = panel.getByRole('button', { name: '立即验证' });
  const strategy = panel.getByRole('combobox', { name: '隔离策略' });
  const threshold = panel.getByRole('spinbutton', { name: '置信度阈值' });
  const result = panel.locator('.helper-fp-result');
  const confirm = panel.locator('.helper-native-shared');
  const flag = panel.locator('summary .helper-fp-flag');
  await picker.locator('option[value="alias"]').waitFor({ state: 'attached' });
  assert.equal(await picker.locator('option[value="alias"]').isDisabled(), true);
  assert.equal(await panel.locator('input[name=model], [name=expected]').count(), 0);
  assert.equal(await trial.isDisabled(), true, 'no implicit model choice');
  await picker.selectOption('gpt-6.3-astra');
  assert.equal(await dialog.locator('.modal-footer button[type=submit]').isDisabled(), true, 'shared schedule stays read-only');
  assert.equal(await panel.getByLabel('验证间隔').inputValue(), '30');
  assert.equal(await strategy.inputValue(), 'pessimistic');
  assert.equal(await threshold.inputValue(), '95');
  assert.match(await panel.innerText(), /悲观策略.*低于 95%.*立即停止整个账号/);
  const provision = panel.getByRole('button', { name: '创建专属测试组并启用' });
  for (const invalid of ['', '0', '101', '89.5']) {
    await threshold.fill(invalid);
    assert(await trial.isDisabled() && await provision.isDisabled());
    assert.match(await panel.innerText(), /1 到 100 的整数/);
  }
  for (const valid of ['1', '100', '95']) {
    await threshold.fill(valid);
    assert(await trial.isEnabled() && await provision.isEnabled());
  }
  assert.deepEqual(operations(), [['GET', '', undefined], ['GET', '/models', undefined]]);
  await click('立即验证');
  await panel.getByText(/最多发出 3 次模型请求/).waitFor();
  assert.deepEqual(operations().at(-1), ['POST', '/preview', { action: 'test', model: 'gpt-6.3-astra', api: 'responses',
    method: 'text', interval_minutes: 30, strategy: 'pessimistic', threshold: 95 }]);
  assert.match(await panel.innerText(), /#3、#5/);
  await click('返回修改');
  assert.equal(operations().length, 3, 'backing out of provisioning costs nothing');
  await panel.getByLabel('验证方法').selectOption('double');
  await panel.getByLabel('接口协议').selectOption('cc');
  await strategy.selectOption('optimistic'); await threshold.fill('90');
  assert.match(await panel.innerText(), /乐观策略.*模型不符或置信度低于 90%.*10 分钟复测.*交替.*连续 3 次异常.*计数清零.*只算一次验证/);
  await click('创建专属测试组并启用');
  await confirm.getByText(/额外复测 2 次.*完整验证.*6 次模型请求.*18 次请求/).waitFor();
  assert.match(await confirm.innerText(), /乐观策略.*低于 90%.*10 分钟复测/);
  await click('返回修改');
  await click('立即验证');
  await panel.getByText(/最多发出 6 次模型请求/).waitFor();
  assert.match(await confirm.innerText(), /乐观策略 · 置信度阈值 90%.*本次只显示试测结果/);
  assert.doesNotMatch(await confirm.innerText(), /额外复测|18 次请求/);
  assert.equal(await picker.isDisabled(), true);
  assert(await strategy.isDisabled() && await threshold.isDisabled());
  await panel.getByRole('button', { name: '创建测试资源并验证' }).evaluate(button => { button.click(); button.click(); });
  await panel.getByText(/正在验证，完成后/).waitFor();
  assert.deepEqual(operations().at(-1), ['POST', '/confirm', { token: `one-use-${count}` }]);
  await result.getByText('试测未通过 · 模型指纹不符').waitFor({ timeout: 10000 });
  assert.equal(operations().filter(([, op]) => op === '/confirm').length, 1);
  assert.equal(await result.getAttribute('data-tone'), 'failed');
  assert.equal(await result.evaluate(n => getComputedStyle(n).backgroundColor), 'rgb(254, 242, 242)');
  assert.deepEqual(await result.locator('dd').allTextContents(), ['gpt-6.3-astra', 'gpt-5.6-luna', '99.974487%']);
  assert.match(await result.innerText(), /试测未改变账号调度/);
  assert.equal(await picker.inputValue(), 'gpt-6.3-astra', 'a test and its poll preserve the draft');
  assert.equal(await strategy.inputValue(), 'optimistic');
  assert.equal(await threshold.inputValue(), '90');
  assert.doesNotMatch(await result.innerText(), /当次策略|当时连续异常/, 'old results never inherit the draft');
  await dialog.screenshot({ path: `${directory}/fingerprint-mismatch.png` });
  await picker.selectOption('gpt-5.6-luna');
  assert.equal(await result.locator('dd').first().textContent(), 'gpt-6.3-astra', 'draft is not the recorded request');
  await close();

  // An enabled switch does not override an upstream pause. The previous 429 is history,
  // not a new test result, and the status shown on open is never a client-side lock.
  state.last = { ...state.last, status: 'error', message: 'HTTP 429（上次请求）' };
  fingerprint.block = { reason: '账号用量已达到原站 95% 自动停调阈值（5 小时窗口）', until: '2030-01-10T08:30:00Z' };
  await open();
  await dialog.getByText(/原站调度开关：开启/).waitFor();
  await dialog.getByText(/95% 自动停调阈值.*原站不可调度时.*本次限制截至 2030\/01\/\d\d \d\d:\d\d/).waitFor();
  await panel.locator('summary').click();
  await panel.getByText(/95% 自动停调阈值/).waitFor();
  await result.getByText('上次试测无有效结果').waitFor();
  await picker.selectOption('gpt-6.3-astra');
  await panel.getByLabel('验证方法').selectOption('double');
  await panel.getByLabel('接口协议').selectOption('cc');
  await threshold.fill('84');
  const beforePause = calls.length;
  paused = { ...fingerprint.block, operation: '/preview' };
  await trial.evaluate(button => { button.click(); button.click(); });
  await panel.getByText(/95% 自动停调阈值.*本次未发起指纹检测.*本次限制截至/).waitFor();
  assert.equal(await dialog.getByText(/95% 自动停调阈值/).count(), 1);
  assert.equal(await trial.isEnabled(), true);
  assert.deepEqual(calls.slice(beforePause).map(c => c.path), [path + '/preview']);
  paused = { reason: '账号已停用', until: null, operation: '/confirm' };
  await trial.evaluate(button => { button.click(); button.click(); });
  await panel.getByText('账号已停用，本次未发起指纹检测。', { exact: true }).waitFor();
  await frames();
  assert.deepEqual(calls.slice(beforePause).map(c => c.path), [path + '/preview', path + '/preview', path + '/confirm'], 'a confirmed skip does not re-read or retry');
  assert.doesNotMatch(await dialog.innerText(), /自动停调阈值|本次限制截至|重新读取状态|恢复调度/);
  assert.match(await result.innerText(), /HTTP 429/);
  assert.equal(await panel.getByLabel('验证方法').inputValue(), 'double');
  assert.equal(await trial.isEnabled(), true);
  paused = fingerprint.block = undefined;
  resourceIssue = true;
  await click('立即验证'); await panel.getByText('专用 Key #2 已停用，请检查测试资源。').waitFor();
  assert.doesNotMatch(await panel.innerText(), /重新读取状态|本次未发起指纹检测/);
  const beforeRepair = operations().length;
  const previewRepair = async () => {
    await click('检查测试资源'); await panel.getByText('原测试组唯一的专用 Key 已停用。').waitFor();
    await click('修复专用 Key'); await panel.getByText('仅启用原专用 Key，不发起试测。').waitFor();
  };
  await previewRepair(); await click('返回修改');
  assert.deepEqual(operations().slice(beforeRepair), [['POST', '/resources/check', undefined], ['POST', '/resources/preview', { action: 'activate' }]]);
  failRepair = true; await previewRepair(); await click('确认修复专用 Key');
  await panel.getByText(/修复结果待核对/).waitFor();
  assert(await trial.isEnabled());
  failRepair = false; await previewRepair();
  await panel.getByRole('button', { name: '确认修复专用 Key' }).evaluate(b => { b.click(); b.click(); });
  await panel.getByText('专用 Key 已核对并更新，未发起试测。').waitFor();
  assert.equal(operations().slice(beforeRepair).filter(([, op]) => op === '/resources/confirm').length, 2);
  assert(operations().slice(beforeRepair).every(([, op]) => op.startsWith('/resources/')));
  assert.deepEqual(operations().at(-1)[2], { token: 'repair-preview' });
  assert.equal(await panel.getByLabel('验证方法').inputValue(), 'double');
  assert.equal(await picker.inputValue(), 'gpt-6.3-astra');
  assert.equal(await threshold.inputValue(), '84', 'pauses and resource repairs keep the draft threshold');
  assert.match(await result.innerText(), /HTTP 429/);
  const beforeDirect = operations().length;
  await trial.evaluate(button => { button.click(); button.click(); });
  await panel.getByText(/正在验证，完成后/).waitFor();
  assert.equal(await result.count(), 0, 'a previous failure cannot be mistaken for the pending test');
  assert.doesNotMatch(await dialog.innerText(), /本次未发起指纹检测|账号已停用|HTTP 429/);
  assert.deepEqual(operations().slice(beforeDirect).map(([, op]) => op), ['/preview', '/confirm'], 'one click reuses the existing resources with no payment prompt');
  await panel.locator('summary').getByText('上次试测未通过').waitFor({ timeout: 10000 });
  assert.equal(operations().filter(([, op]) => op === '/models').length, 2, 'only reopening the panel re-fetches the model picker');
  await panel.getByLabel('验证方法').selectOption('image');
  await panel.getByLabel('验证间隔').selectOption('720');
  await panel.getByLabel('接口协议').selectOption('gemini');
  await click('启用定时验证');
  await panel.getByText(/每 720 分钟/).waitFor();
  assert.deepEqual(operations().at(-1), ['POST', '/preview', { action: 'enable', model: 'gpt-6.3-astra', api: 'gemini',
    method: 'image', interval_minutes: 720, strategy: 'pessimistic', threshold: 84 }]);
  assert.match(await confirm.innerText(), /复用专属测试组/);
  assert.match(await confirm.innerText(), /悲观策略.*84%.*立即停止整个账号/);
  assert.doesNotMatch(await confirm.innerText(), /额外复测/);
  await click('返回修改');
  await strategy.selectOption('optimistic'); await threshold.fill('90');
  await click('启用定时验证');
  await confirm.getByText(/额外复测 2 次.*完整验证.*3 次模型请求.*9 次请求/).waitFor();
  assert.deepEqual(operations().at(-1), ['POST', '/preview', { action: 'enable', model: 'gpt-6.3-astra', api: 'gemini',
    method: 'image', interval_minutes: 720, strategy: 'optimistic', threshold: 90 }]);
  await click('确认启用定时验证');
  await panel.getByText(/定时验证：已启用.*乐观策略.*90%/).waitFor();
  await close();
  await mark(1).waitFor();
  assert(await mark(1).evaluate(n => n.previousElementSibling.matches('.helper-native-plan-alarm') &&
    n.previousElementSibling.previousElementSibling.title === '同步并保存上游分组名称与备注'));
  assert.equal(await mark(1).evaluate(n => getComputedStyle(n).color), 'rgb(109, 40, 217)');
  assert.equal(await alarm.evaluate(n => getComputedStyle(n).color), 'rgb(15, 118, 110)');
  await alarm.focus(); await page.keyboard.press('Tab');
  await tip.getByText('定时指纹验证已启用').waitFor();
  assert(await mark(1).evaluate(n => n === document.activeElement));
  await page.keyboard.press('Escape'); await tip.waitFor({ state: 'hidden' });
  await mark(1).hover(); await tip.getByText(/未参与调度时跳过当轮/).waitFor();
  await page.screenshot({ path: `${directory}/fingerprint-marks.png` });
  const markStart = calls.length;
  await mark(1).click(); await picker.locator('option[value="alias"]').waitFor({ state: 'attached' });
  assert(await panel.evaluate(n => n.open));
  assert(calls.slice(markStart).every(call => call.method === 'GET'));
  assert.equal(await strategy.inputValue(), 'optimistic');
  assert.equal(await threshold.inputValue(), '90');
  await close();

  // Only the current scheduled streak controls the pending warning. last can be a
  // manual test of a different draft, or an old anomaly retained after a reset.
  const scheduled = { at: '2027-01-01T10:30:00Z', status: 'recheck', manual: false, strategy: 'optimistic', threshold: 90,
    model: state.model, prediction: state.model, probability: 0.87, message: '置信度低于 90%', streak: 1 };
  state = { ...state, last: scheduled, streak: 1, next_at: '2027-01-01T10:40:00Z' };
  fingerprint.summary = { enabled: true, isolated: false, streak: 1, last: { status: 'recheck', manual: false } };
  const beforePending = operations().length;
  await open();
  assert.match(await flag.innerText(), /连续异常 1\/3.*待复测/);
  assert.equal(operations().length, beforePending);
  await panel.locator('summary').click();
  await result.getByText('上次定时验证异常 · 置信度低于 90%').waitFor();
  assert.equal(await result.getAttribute('data-tone'), 'recheck');
  assert.equal(await result.evaluate(n => getComputedStyle(n).backgroundColor), 'rgb(255, 251, 235)');
  assert.doesNotMatch(await result.innerText(), /无有效结果|无法据此判断/);
  assert.match(await result.innerText(), /当时连续异常\s*1\/3/);
  await panel.getByText(/定时验证连续异常 1\/3，尚未隔离。下次复测：\d{4}\/\d\d\/\d\d \d\d:\d\d/).waitFor();
  await close();
  state = { ...state, streak: 2, next_at: '2027-01-01T10:50:00Z',
    last: { ...scheduled, at: state.next_at, streak: 2, prediction: mismatch.prediction, message: mismatch.message } };
  fingerprint.summary.streak = 2;
  await open(); await panel.locator('summary').click();
  await result.getByText('上次定时验证异常 · 模型指纹不符').waitFor();
  await strategy.selectOption('pessimistic'); await threshold.fill('81');
  assert.match(await result.innerText(), /乐观策略 · 置信度阈值 90%/);
  const warning = panel.locator('.helper-fp-status .warning').filter({ hasText: /连续异常 2\/3/ });
  const deadline = await warning.innerText();
  await dialog.screenshot({ path: `${directory}/fingerprint-policy.png` });
  await click('立即验证');
  await panel.getByText(/正在验证，完成后/).waitFor();
  assert.equal(await warning.innerText(), deadline);
  assert.equal(preview.action, 'test'); assert.equal(preview.strategy, 'pessimistic'); assert.equal(preview.threshold, 81);
  await result.getByText(/试测未通过 · 模型指纹不符/).waitFor({ timeout: 10000 });
  assert.match(await result.innerText(), /悲观策略 · 置信度阈值 81%/);
  assert.doesNotMatch(await result.innerText(), /当时连续异常/);
  assert.match(await panel.locator('.helper-native-summary').innerText(), /乐观策略 · 置信度阈值 90%/);
  assert.equal(await warning.innerText(), deadline);
  await panel.locator('summary').click();
  assert.match(await flag.innerText(), /连续异常 2\/3.*待复测/);
  assert.equal(await flag.getAttribute('data-tone'), 'recheck');
  await close();
  state = { ...state, streak: 0, last: scheduled, next_at: '2027-01-01T22:30:00Z' };
  fingerprint.summary = { ...fingerprint.summary, streak: 0 };
  await open(); await panel.locator('summary').click();
  await result.getByText('上次定时验证异常 · 置信度低于 90%').waitFor();
  assert.doesNotMatch(await panel.innerText(), /待复测|下次复测|尚未隔离/);
  await close();
  state = { ...state, needs_reselection: true, streak: 1, next_at: null, last: { ...scheduled, threshold: undefined } };
  fingerprint.summary = { ...fingerprint.summary, needs_reselection: true, streak: 1 };
  await open();
  assert.match(await flag.innerText(), /请重选模型/);
  await panel.locator('summary').click();
  await picker.locator('option[value="alias"]').waitFor({ state: 'attached' });
  assert.equal(await picker.inputValue(), '');
  assert(await trial.isDisabled());
  assert.doesNotMatch(await panel.innerText(), /待复测|下次复测|当次策略|当时连续异常/);
  await close();
  state.needs_reselection = false;
  state.isolated = state.stop_unconfirmed = true;
  state.streak = 3;
  state.last = { ...mismatch, manual: false, prediction: '<img src=x>', strategy: 'optimistic', threshold: 90, streak: 3 };
  fingerprint.summary = { enabled: true, isolated: true, stop_unconfirmed: true, last: { status: 'failed', manual: false } };
  items = null;
  const foreground = async () => {
    const response = page.waitForResponse(r => r.url().includes('/schedule-summaries?'));
    await page.evaluate(() => { window.dispatchEvent(new Event('blur')); window.dispatchEvent(new Event('focus')); window.dispatchEvent(new Event('focus')); });
    await (await response).finished(); await frames(); await frames();
  };
  second = { enabled: true, isolated: false, skipped: true };
  const returned = calls.length;
  await foreground();
  assert.equal(calls.slice(returned).filter(c => c.path.includes('/schedule-summaries?')).length, 1);
  assert.match(await mark(1).getAttribute('aria-label'), /已隔离.*停调度待确认/);
  assert.equal(await mark(1).evaluate(n => getComputedStyle(n).color), 'rgb(185, 28, 28)');
  assert.equal(await mark(2).count(), 1, 'OAuth rows do not have an upstream sync button');
  assert(await mark(2).evaluate(n => n.previousElementSibling.matches('span.font-medium') && n.closest('td').cellIndex === 1));
  assert.match(await action(2).getAttribute('aria-label'), /指纹验证已启用.*已跳过/);
  await row(2).evaluate(tr => {
    const name = tr.cells[1].querySelector('span.font-medium');
    const holder = document.createElement('span'), link = document.createElement('a');
    link.className = name.className; link.textContent = name.textContent; link.href = '#homepage';
    holder.append(link); name.replaceWith(holder);
    tr.dataset.index = '2'; tr.cells[0].textContent = '#2';
    tr.closest('table').tHead.rows[0].cells[0].textContent = '账号ID';
  });
  await frames();
  assert(await mark(2).evaluate(n => n.previousElementSibling.querySelector('a.font-medium') && !n.closest('a')));
  const oauthStart = calls.length;
  await mark(2).click(); await panel.getByText('原站未返回该账号的模型。').waitFor();
  assert(await panel.evaluate(n => n.open));
  assert(calls.slice(oauthStart).some(c => c.path === '/_helper/api/accounts/2/fingerprint'));
  assert(calls.slice(oauthStart).every(c => c.method === 'GET'));
  await close();
  await row(2).evaluate(tr => { tr.cells[1].hidden = true; }); await frames();
  assert(await mark(2).evaluate(n => n.previousElementSibling.matches('[data-helper-native-action="accounts"]')));
  await row(2).evaluate(tr => { tr.cells[1].hidden = false; }); await frames();
  assert.equal(await mark(2).count(), 1);
  const desktop = page.viewportSize();
  await page.setViewportSize({ width: 390, height: 844 });
  await page.evaluate(() => document.documentElement.classList.add('dark')); await frames();
  const mobileMark = page.locator('[data-helper-native-card]').filter({ hasText: 'demo-account-2@' }).locator('.helper-native-plan-fingerprint');
  await mobileMark.waitFor();
  assert(await mobileMark.evaluate(n => n.closest('[data-field="name"]') && n.getBoundingClientRect().right <= innerWidth));
  await page.evaluate(() => document.documentElement.classList.remove('dark'));
  await page.setViewportSize(desktop); await frames();
  await page.evaluate(() => fixture.sync(2, 1));
  await mark(2).waitFor();
  assert(await mark(2).evaluate(n => n.previousElementSibling.title === '同步并保存上游分组名称与备注'));
  assert.equal(await row(2).locator('.helper-native-plan-alarm').count(), 0);
  await page.evaluate(() => fixture.sync(2, 2)); await frames();
  assert.equal(await mark(2).count(), 1);
  assert(await mark(2).evaluate(n => n.previousElementSibling.matches('[data-helper-native-action="accounts"]')));
  await page.evaluate(() => fixture.sync(2, 0));
  second = null;
  await open();
  await panel.locator('summary').getByText('隔离中 · 停调度待确认').waitFor();
  await panel.locator('summary').click();
  await panel.getByText(/已隔离此账号。原站停止调度尚未确认/).waitFor();
  await panel.getByText('模拟模型读取失败').waitFor();
  assert.equal(await result.locator('dd').first().textContent(), '未记录', 'do not infer the request from saved settings');
  assert.match(await result.innerText(), /当时连续异常\s*3\/3/);
  assert.doesNotMatch(await panel.innerText(), /下次复测|待复测/);
  assert.equal(await panel.locator('img').count(), 0);
  assert.doesNotMatch(await result.innerText(), /本次试测/);
  await click('停用验证'); await click('确认停用验证');
  await panel.getByText(/定时验证：未启用/).waitFor();
  assert.equal(state.isolated, true);
  await mark(1).waitFor();
  assert.equal(await mark(1).getAttribute('data-helper-fingerprint'), 'isolated');
  await click('解除隔离'); await click('确认解除隔离');
  await panel.getByRole('button', { name: '启用定时验证' }).waitFor();
  await mark(1).waitFor({ state: 'detached' });
  await alarm.waitFor();
  assert.deepEqual(operations().slice(-2), [['POST', '/disable', undefined], ['POST', '/release', undefined]]);
  assert(!calls.slice(start).some(c => c.method === 'PUT'), 'fingerprint actions never save the schedule');
  assert.equal(await trial.isDisabled(), true);
  items = [];
  await click('重新读取模型');
  await panel.getByText('原站未返回该账号的模型。').waitFor();
  assert.equal(await trial.isDisabled(), true);
  items = models;
  await click('重新读取模型');
  await picker.locator('option[value="alias"]').waitFor({ state: 'attached' });
  assert.equal(await picker.inputValue(), 'gpt-6.3-astra');
  await close();
  fingerprint.summary = { enabled: false, last: { status: 'failed', manual: true } };
  state.last = { ...mismatch, model: 'very-long-model-name-'.repeat(6) };
  await open();
  await panel.locator('summary').getByText('上次试测未通过').waitFor();
  await panel.locator('summary').click();
  await result.waitFor();
  const viewport = page.viewportSize();
  await page.setViewportSize({ width: 390, height: 844 });
  await page.evaluate(() => document.documentElement.classList.add('dark'));
  await frames();
  assert.equal(await result.evaluate(n => getComputedStyle(n).color), 'rgb(254, 202, 202)');
  assert(await dialog.locator('.modal-body').evaluate(n => n.scrollWidth <= n.clientWidth + 1), 'model IDs wrap on narrow screens');
  await page.evaluate(() => document.documentElement.classList.remove('dark'));
  await page.setViewportSize(viewport);
  await close();
  fingerprint.summary = undefined;
  state.resource = { ...resource, ready: false, stage: 'key_disabled' };
  state.last = { status: 'error', manual: false, message: '无法归属' };
  await open(); await panel.locator('summary').click();
  await panel.getByText(/未绑定的 Key 已停用/).waitFor();
  assert.equal(await result.getAttribute('data-tone'), 'error');
  assert.match(await panel.innerText(), /密钥 1（#2）/);
  await close();
  state.last = { ...mismatch, status: 'passed', message: '指纹匹配', model: mismatch.prediction };
  await open(); await panel.locator('summary').click();
  await result.getByText('试测通过').waitFor();
  assert.equal(await result.getAttribute('data-tone'), 'passed');
  await close();
  const reason = '有效样本 2/3 · 第 3 条响应未完整结束';
  state.last = { at: '2026-12-31T05:40:00Z', status: 'error', manual: true, message: reason, model: 'gpt-5.6-luna',
    method: 'double', api: 'cc', round: 2, elapsed_ms: 14250, diagnostic: { code: 'incomplete', valid_samples: 2, failed_sample: 3 } };
  state.enabled = true;
  state.last_skip = { at: '2026-12-31T06:00:00Z', message: '账号未开启调度，已跳过本次验证' };
  state.next_at = '2026-12-31T18:00:00Z';
  state.alert = { status: 'needs_review', sent: 1, total: 2, message: '请核对发送记录' };
  await open(); await panel.locator('summary').click();
  await panel.locator('summary').getByText('最近一轮已跳过').waitFor();
  await panel.getByText(/最近跳过：.*账号未开启调度/).waitFor();
  assert.match(await panel.innerText(), /隔离告警：待核对（1\/2） · 请核对发送记录/);
  assert.equal((await result.innerText()).split(reason).length, 2, 'do not render a diagnostic twice');
  assert.deepEqual(await result.locator('dd').allTextContents(), ['gpt-5.6-luna', 'Chat Completions', '连续两轮文字复测', '第 2 轮', '14.25 秒']);
  assert.match(await result.innerText(), /试测无有效结果/);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.evaluate(() => document.documentElement.classList.add('dark'));
  await result.scrollIntoViewIfNeeded();
  assert(await dialog.locator('.modal-body').evaluate(n => n.scrollWidth <= n.clientWidth + 1));
  await dialog.screenshot({ path: `${directory}/fingerprint-diagnostic-mobile-dark.png` });
  await page.evaluate(() => document.documentElement.classList.remove('dark'));
  await page.setViewportSize(viewport); await close();
  state.last.at = '2026-12-31T07:00:00Z';
  await open(); await panel.locator('summary').click();
  await panel.locator('summary').getByText('上次无有效结果').waitFor();
  await panel.locator('.helper-native-summary').getByText(/最近跳过/).waitFor();
  await close();
  await foreground(); await mark(1).waitFor();
  await page.evaluate(() => fixture.recycle(33)); await frames();
  assert.equal(await row(33).locator('[data-helper-fingerprint]').count(), 0, 'a reused row never carries the previous fingerprint');
  await page.evaluate(() => fixture.rows([1, 2])); await mark(1).waitFor();
  await page.clock.install();

  // Only a structured refusal before a probe can rule out a paid request.
  const settingsLimit = { code: 'probe_rate_limited', stage: 'settings', message: '原站面板限流（核对站点设置），本次未发起模型请求。' };
  const previewLimit = { ...settingsLimit, stage: 'preview', message: '原站面板限流（验证预检），本次未发起模型请求。' };
  const confirmLimit = { ...settingsLimit, stage: 'confirm', message: '原站面板限流（确认前检查），本次未发起模型请求。' };
  const savedResource = state.resource;
  state.resource = resource;
  refusal = { operation: '', detail: settingsLimit };
  await open(); await panel.locator('summary').click();
  await panel.getByText(/操作过于频繁/).waitFor();
  assert.doesNotMatch(await panel.innerText(), /面板限流|未发起模型请求/);
  refusal = undefined;
  await click('重新读取状态');
  await picker.selectOption('gpt-5.6-luna'); await threshold.fill('83');
  const update = panel.getByRole('button', { name: '更新定时验证' });
  const beforeLimit = calls.length;
  refusal = { operation: '/preview', detail: previewLimit };
  await trial.evaluate(b => { b.click(); b.click(); });
  await panel.getByText(previewLimit.message + '请 3 秒后再试。', { exact: true }).waitFor();
  assert(await trial.isDisabled() && await update.isEnabled());
  assert.equal(await threshold.inputValue(), '83');
  assert.equal(await picker.inputValue(), 'gpt-5.6-luna');
  await picker.selectOption('gpt-6.3-astra'); await strategy.selectOption('pessimistic'); await threshold.fill('82');
  assert(await trial.isDisabled() && await update.isEnabled());
  await trial.dispatchEvent('click');
  await page.clock.fastForward(6000); await frames();
  assert(await trial.isEnabled());
  assert(await panel.getByText(previewLimit.message, { exact: true }).isVisible());
  assert.deepEqual(calls.slice(beforeLimit).map(c => c.path), [path + '/preview'], 'no retry, poll or row refresh at expiry');
  refusal = { operation: '/confirm', detail: confirmLimit };
  await click('立即验证');
  await panel.getByText(confirmLimit.message + '请 3 秒后再试。', { exact: true }).waitFor();
  assert(await trial.isDisabled() && await update.isEnabled());
  assert(await panel.getByRole('button', { name: '检查测试资源' }).isEnabled());
  assert(await dialog.locator('.modal-footer button[type=submit]').isDisabled());
  assert.equal(await threshold.inputValue(), '82');
  await threshold.fill('0'); await page.clock.fastForward(6000); await frames();
  assert(await trial.isDisabled() && await update.isDisabled(), 'expiry cannot bypass invalid input');
  assert(await panel.getByText(confirmLimit.message, { exact: true }).isVisible());
  assert.deepEqual(calls.slice(beforeLimit).map(c => c.path), [path + '/preview', path + '/preview', path + '/confirm'], 'a refused confirm must not refresh the row');
  await threshold.fill('82');
  const identityLimit = { ...settingsLimit, stage: 'identity', message: '原站面板限流（核对管理员身份），本次未发起模型请求。' };
  refusal = { operation: '/preview', detail: { ...identityLimit, message: 'unexpected server text' }, retry: '13' };
  await click('立即验证');
  await panel.getByText(identityLimit.message + '请 13 秒后再试。', { exact: true }).waitFor();
  assert.doesNotMatch(await panel.innerText(), /unexpected server text/);
  await page.clock.fastForward(14000); await frames();
  assert(await trial.isEnabled());
  refusal = { operation: '/confirm', detail: settingsLimit };
  await update.click(); await click('确认启用定时验证');
  await panel.getByText(settingsLimit.message + '请 3 秒后再试。', { exact: true }).waitFor();
  assert(await trial.isDisabled() && await update.isEnabled());
  await update.click(); await confirm.waitFor();
  await page.clock.fastForward(6000); await frames();
  assert(await confirm.isVisible() && await trial.isDisabled(), 'expiry cannot dismiss a newer confirmation or unlock its fields');
  await click('返回修改');
  for (const invalid of [{ detail: 'rate limit' }, { detail: confirmLimit }, { detail: previewLimit, retry: '0' },
    { detail: { ...previewLimit, stage: 'unknown', message: 'unexpected server text' } }]) {
    refusal = { operation: '/preview', ...invalid };
    await click('立即验证'); await panel.getByText(/操作过于频繁/).waitFor();
    assert.doesNotMatch(await panel.innerText(), /面板限流|未发起模型请求|unexpected server text/);
    assert(await trial.isEnabled());
  }
  refusal = { operation: '/confirm', status: 504, detail: confirmLimit };
  const beforeUnknown = operations().length;
  await click('立即验证'); await panel.getByText(/无法确认操作结果.*勿重复提交/).waitFor();
  await page.clock.fastForward(6000); await frames();
  assert(await trial.isDisabled());
  assert.doesNotMatch(await panel.innerText(), /面板限流|未发起模型请求/);
  assert.deepEqual(operations().slice(beforeUnknown).map(([, op]) => op), ['/preview', '/confirm']);
  refusal = undefined;
  await close();
  state.resource = savedResource;
  state.running = true;
  await foreground();
  assert.match(await mark(1).getAttribute('aria-label'), /正在验证/);
  state.running = false; state.isolated = true; state.stop_unconfirmed = false;
  const beforeFinish = calls.length;
  const finished = page.waitForResponse(r => r.url().includes('/schedule-summaries?'));
  await page.clock.fastForward(16000); await (await finished).finished(); await frames();
  assert.match(await mark(1).getAttribute('aria-label'), /已隔离.*已确认停止新调度/);
  await page.clock.fastForward(30000); await frames();
  assert.deepEqual(calls.slice(beforeFinish).map(c => c.path), ['/_helper/api/accounts/schedule-summaries?account_id=1'],
    'once the running job finishes, no detail read or additional polling');
  // An AccountGroupsCell badge without an actual group ID is ambiguous, even on
  // the right account. Neither another account nor an editor may be affected.
  await page.evaluate(() => {
    for (const cell of document.querySelectorAll('tbody td:first-child')) cell.insertAdjacentHTML('beforeend',
      '<div class="relative max-w-56"><div class="flex flex-wrap gap-1"><span>Gemini 分组</span><span data-group-id="4">Gemini 分组</span></div></div>');
    document.body.insertAdjacentHTML('beforeend', '<form id="native-editor"><input data-group-id="4" type="checkbox" checked></form>');
  });
  await bar.waitFor();
  assert.equal(await row(1).locator('.flex-wrap span:visible').count(), 1);
  assert.equal(await row(2).locator('.flex-wrap span:visible').count(), 2);
  assert.equal(await page.locator('#native-editor input').isChecked(), true);
  assert.equal(await page.locator('#native-editor input').isVisible(), true);
  assert.equal(resourceReads.length, before + 1);
  await row(1).evaluate(tr => { tr.dataset.index = '1'; tr.cells[0].firstElementChild.textContent = '#3'; });
  await row(1).locator('[data-helper-native-action="accounts"]').click(); await frames();
  await dialog.getByText(/请在原站列设置中显示 ID/).waitFor();
  assert.equal(await panel.count(), 0, 'a row index cannot identify the target account');
  await close();
  await page.evaluate(() => fixture.route('groups'));
  await bar.getByText(/显示测试资源/).waitFor();
  assert.equal(await row(3).isVisible(), true, 'same-name business group is not folded');
  assert.equal(await row(4).isVisible(), false);
  await toggle.click(); await row(4).waitFor();
  await page.evaluate(() => { fixture.rows([4]); document.querySelector('.table-page-layout').insertAdjacentHTML('beforeend', '<button id="next-page">下一页</button>'); });
  await bar.getByText(/本页全部为测试资源/).waitFor();
  assert.equal(await page.locator('#next-page').isVisible(), true);
  await page.evaluate(() => fixture.recycle(5)); await row(5).waitFor(); await bar.waitFor({ state: 'detached' });
  assert.equal(resourceReads.length, before + 2, 'recycled list does not refetch');
  // The groups still fold for a second admin, but /keys is owner-scoped.
  fingerprint.items.push({ account_id: 8, group_id: 6, key_id: 2, group_name: '专属组' });
  await page.evaluate(() => {
    fixture.route('keys'); fixture.rows([1, 2, 3]);
    // KeysView v0.2.33: selection is controlled. In one tick every event
    // starts from the same selectedKeys; the new props arrive in a microtask.
    window.keySelection = [];
    window.changes = [];
    window.wireSelection = mobile => {
      const root = document.querySelector('.table-scroll-container');
      const items = mobile ? [...root.querySelectorAll('[data-field="id"]')].map(n => n.parentElement.parentElement) : [...root.querySelectorAll('tbody tr')];
      const header = mobile ? document.createElement('div') : root.querySelector('thead th');
      if (mobile) items[0].before(header);
      header.innerHTML = `<label><input type="checkbox" data-test="${mobile ? 'select-all-mobile' : 'select-all'}">全选</label>`;
      const all = header.querySelector('input');
      const boxes = items.map((n, i) => {
        if (mobile) n.firstElementChild.insertAdjacentHTML('afterbegin', '<div><input type="checkbox" data-test="select-row"></div>');
        const box = n.querySelector('input[data-test="select-row"]');
        box.onclick = e => e.stopPropagation();
        box.onchange = () => {
          const next = new Set(keySelection);
          if (box.checked) next.add(i + 1); else next.delete(i + 1);
          changes.push(i + 1); queueMicrotask(() => render([...next]));
        };
        return box;
      });
      function render(ids) {
        window.keySelection = ids;
        boxes.forEach((box, i) => { box.checked = ids.includes(i + 1); });
        all.checked = ids.length === boxes.length;
        all.indeterminate = !!ids.length && !all.checked;
      }
      all.onchange = e => { changes.push('all'); render(e.target.checked ? [1, 2, 3] : []); };
      render([]);
    };
    wireSelection(false);
  });
  const select = page.locator('[data-test="select-all"]');
  const selected = () => page.evaluate(() => keySelection);
  await bar.getByText(/全选仅作用于/).waitFor();
  assert.equal(await row(2).isVisible(), false);
  await select.click(); await frames();
  assert.deepEqual(await selected(), [1, 3]);
  assert.equal(await select.isChecked(), true);
  await select.press('Space'); await frames();
  assert.deepEqual(await selected(), []);
  assert.deepEqual(await page.evaluate(() => changes), [1, 3, 1, 3], 'no transient selection of a folded key');
  await select.evaluate(old => {
    const next = old.cloneNode(); next.onchange = old.onchange;
    old.replaceWith(next); next.click(); // before MutationObserver's next frame
  });
  await bar.getByText(/中止全选/).waitFor();
  assert.deepEqual(await selected(), []);
  await row(2).waitFor();
  await select.click(); await frames();
  assert.deepEqual(await selected(), [1, 2, 3]);
  await bar.getByText(/测试密钥已选中/).waitFor();
  assert.equal(await toggle.isDisabled(), true);
  await select.click(); await frames();
  await toggle.click(); await bar.getByText(/全选仅作用于/).waitFor();
  await toggle.click(); await row(2).waitFor(); await toggle.click(); await bar.getByText(/全选仅作用于/).waitFor();
  await page.evaluate(() => document.querySelector('tbody').insertAdjacentHTML('afterbegin', '<tr aria-hidden="true"><td colspan="7"></td></tr>'));
  await bar.getByText(/虚拟滚动/).waitFor();
  assert.equal(await row(2).isVisible(), true);
  await page.evaluate(() => { document.querySelector('tr[aria-hidden]').remove(); document.querySelector('tr[data-row-id="2"]').removeAttribute('data-row-id'); });
  await bar.getByText(/无法核实/).waitFor();
  await page.evaluate(() => { fixture.rows([2]); wireSelection(false); });
  await bar.getByText(/本页全部为测试资源/).waitFor();
  assert.equal(await select.isDisabled(), true, 'no silent selection when there are zero business keys');
  await toggle.click(); await row(2).waitFor();
  assert.equal(await select.isDisabled(), false);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.evaluate(() => { fixture.rows([1, 2, 3]); wireSelection(true); });
  await bar.getByText(/全选仅作用于/).waitFor();
  const mobileSelect = page.locator('[data-test="select-all-mobile"]');
  await mobileSelect.click(); await frames();
  assert.deepEqual(await selected(), [1, 3]);
  assert.equal(resourceReads.length, before + 3);
  const denied = page.waitForResponse(r => r.url().endsWith('/native/fingerprint-resources') && r.status() === 403);
  await page.evaluate(() => fixture.identity('fixture-user-jwt')); await denied; await frames();
  assert.equal(await bar.count(), 0);
  assert.equal(await page.locator('[data-helper-fp-folded]').count(), 0);
  assert.equal(await page.locator('[data-helper-native-unavailable]').count(), 0, 'a non-admin retains the original page');
  assert.equal(await mobileSelect.evaluate(n => n.indeterminate), true, 'original selection semantics restored');
  assert.equal(resourceReads.length, before + 4);
  assert.deepEqual(await page.evaluate(() => fixture.keyReads()), []);

  // A fragment is a one-shot read intent. No write, not even a preview, and no need to locate the
  // account in a paged or virtualized table. Duplicate router events must neither close nor reopen it.
  const target = '/admin/accounts#helper-fingerprint-1';
  const schedule = '/_helper/api/accounts/1/schedule';
  const fromLink = calls.length;
  await page.setViewportSize(viewport);
  await page.goto(origin + target);
  await result.getByText('试测无有效结果').waitFor();
  await page.evaluate(() => {
    history.replaceState({ router: true }, '', location.href);
    window.dispatchEvent(new PopStateEvent('popstate'));
    window.dispatchEvent(new HashChangeEvent('hashchange'));
    fixture.rows([2]);
  });
  await frames(); assert(await panel.evaluate(n => n.open));
  await close(); await page.evaluate(() => fixture.render()); await frames();
  assert.equal(await dialog.count(), 0);
  assert.equal(calls.slice(fromLink).filter(c => c.path === schedule).length, 1);
  const beforeBad = calls.length;
  for (const suffix of ['0', '01', '-1', '1?run', '9007199254740992']) {
    await page.evaluate(s => history.replaceState({}, '', '#helper-fingerprint-' + s), suffix);
    await frames();
  }
  assert(!calls.slice(beforeBad).some(c => /\/accounts\/\d+\//.test(c.path)));
  const mismatchRead = page.waitForResponse(r => r.url().endsWith('/accounts/99/schedule'));
  await page.evaluate(() => history.pushState({}, '', '#helper-fingerprint-99'));
  await (await mismatchRead).finished(); await frames();
  assert.equal(await dialog.count(), 0, 'a mismatched account must not open a dialog');
  await page.evaluate(() => { location.hash = 'helper-fingerprint-1'; });
  await result.waitFor();
  assert.equal(await row(1).count(), 0, 'a paged-out account is authenticated on the server');
  await close();
  assert(calls.slice(fromLink).every(c => c.method === 'GET'), 'a navigation can never save, provision or test');
  await page.evaluate(() => history.pushState({}, '', '/admin/accounts'));
  let unblock;
  const held = new Promise(resolve => { unblock = resolve; });
  let received;
  const seen = new Promise(resolve => { received = resolve; });
  await page.route('**' + schedule, async route => {
    const answer = await route.fetch(); received(); await held;
    await route.fulfill({ response: answer });
  }, { times: 1 });
  const prior = calls.length;
  await page.evaluate(url => history.pushState({}, '', url), target);
  await seen;
  assert.equal(await dialog.count(), 0, 'the account must be read back before opening');
  await page.evaluate(() => fixture.identity('fixture-admin-two'));
  unblock(); await action(2).waitFor(); await frames();
  assert.equal(await dialog.count(), 0, 'a late result does not transfer the link to another administrator');
  assert.equal(calls.slice(prior).filter(c => c.path === schedule).length, 1);
  await page.evaluate(() => { fixture.identity('fixture-user-jwt'); history.pushState({}, '', '/admin/accounts'); });
  await page.locator('[data-helper-native-unavailable]').waitFor();
  await page.evaluate(url => history.pushState({}, '', url), target); await frames();
  assert.equal(await dialog.count(), 0);
  assert.equal(calls.slice(prior).filter(c => c.path === schedule).length, 1, 'denied administrator status never reads the target');
  return ['account model picker, one-click fingerprint test, failure/unknown/pass states, independent enable/disable/release',
    'verified pre-call panel limits preserve the draft, expire without replay and differ from status, generic 429 and unknown writes',
    'per-account policy, integer thresholds, recheck costs and pending streak independent of trials and history',
    'independent fingerprint marks, isolation warning, focus refresh, hover and keyboard, recycle and ambiguous anchors',
    'recorded request, diagnostic and latest vs historical skip, read-only account deep link and identity race',
    'ID-only folding, ambiguous account badges, pagination, session and route cleanup',
    'controlled select-all on desktop/mobile, selected test key and virtualized/ambiguous list fallbacks'];
};
