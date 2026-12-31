/* Offline native fingerprint panel and v0.2.33 DataTable controlled-selection regression. */
'use strict';
const assert = require('node:assert/strict');

module.exports = async function run({ page, origin, calls, resourceReads, fingerprint, dialog, close, schedules }) {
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
  let state = { enabled: false, model: '', expected: '', api: 'responses', method: 'text', interval_minutes: 30, threshold: 95,
    isolated: false, running: false, last: null, next_at: null, resource: null };
  let preview, count = 0;
  fingerprint.reply = ({ path: url, body }, send) => {
    switch (url.slice(path.length)) {
      case '':
        if (state.running) state = { ...state, running: false, last: { at: '2026-11-01T00:00:00Z', status: 'failed', manual: true, prediction: '<img src=x>', probability: 0.94, message: '指纹不符' } };
        break;
      case '/preview':
        preview = body;
        return send(200, { token: `one-use-${++count}`, original_groups: [3, 5], group_name: resource.group_name,
          key_name: resource.key_name, ready: !!state.resource, requests: body.method === 'double' ? 6 : 3 });
      case '/confirm':
        if (body.token !== `one-use-${count}`) return send(409, { detail: '预览已失效' });
        if (preview.action === 'test') state = { ...state, resource, running: true };
        else state = { ...state, ...preview, enabled: true, resource, next_at: '2027-01-01T10:30:00Z' };
        break;
      case '/disable': state = { ...state, enabled: false, next_at: null }; break;
      case '/release': state = { ...state, isolated: false }; break;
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
  await panel.getByLabel('请求模型').fill('probe-model');
  assert.equal(await dialog.locator('.modal-footer button[type=submit]').isDisabled(), true, 'shared schedule stays read-only');
  assert.equal(await panel.getByLabel('验证间隔').inputValue(), '30');
  assert.deepEqual(operations(), [['GET', '', undefined]]);
  await click('立即验证');
  await panel.getByText(/最多发出 3 次模型请求/).waitFor();
  assert.deepEqual(operations().at(-1), ['POST', '/preview', { action: 'test', model: 'probe-model', expected: 'probe-model', api: 'responses', method: 'text', interval_minutes: 30 }]);
  assert.match(await panel.innerText(), /#3、#5/);
  await click('返回修改');
  assert.equal(operations().length, 2, 'backing out costs nothing');
  await panel.getByLabel('预期指纹').fill('reference');
  await panel.getByLabel('验证方法').selectOption('double');
  await panel.getByLabel('接口协议').selectOption('cc');
  await click('立即验证');
  await panel.getByText(/最多发出 6 次模型请求/).waitFor();
  assert.equal(await panel.getByLabel('请求模型').isDisabled(), true);
  await panel.getByRole('button', { name: '确认付费验证一次' }).evaluate(button => { button.click(); button.click(); });
  await panel.getByText(/正在验证/).waitFor();
  assert.deepEqual(operations().at(-1), ['POST', '/confirm', { token: `one-use-${count}` }]);
  await panel.getByText(/指纹不符/).waitFor({ timeout: 10000 });
  assert.equal(operations().filter(([, op]) => op === '/confirm').length, 1);
  assert.equal(await panel.locator('img').count(), 0);
  assert.match(await panel.innerText(), /上次试测：.*94%/);
  assert.equal(await panel.getByLabel('预期指纹').inputValue(), 'reference', 'a test and its poll preserve the draft');
  await panel.getByLabel('验证方法').selectOption('image');
  await panel.getByLabel('验证间隔').selectOption('720');
  await panel.getByLabel('接口协议').selectOption('gemini');
  await click('启用定时验证');
  await panel.getByText(/每 720 分钟/).waitFor();
  assert.deepEqual(operations().at(-1), ['POST', '/preview', { action: 'enable', model: 'probe-model', expected: 'reference', api: 'gemini', method: 'image', interval_minutes: 720 }]);
  assert.match(await panel.innerText(), /复用专属测试组/);
  assert.match(await panel.innerText(), /95%.*停止整个账号/);
  await click('确认启用定时验证');
  await panel.getByText(/定时验证：已启用/).waitFor();
  await close();
  state.isolated = state.stop_unconfirmed = true;
  await open(); await panel.locator('summary').click();
  await panel.getByText(/已隔离此账号。原站停止调度尚未确认/).waitFor();
  await click('停用验证'); await click('确认停用验证');
  await panel.getByText(/定时验证：未启用/).waitFor();
  assert.equal(state.isolated, true);
  await click('解除隔离'); await click('确认解除隔离');
  await panel.getByRole('button', { name: '启用定时验证' }).waitFor();
  assert.deepEqual(operations().slice(-2), [['POST', '/disable', undefined], ['POST', '/release', undefined]]);
  assert(!calls.slice(start).some(c => c.method === 'PUT'), 'fingerprint actions never save the schedule');
  await close();
  state.resource = { ...resource, ready: false, stage: 'key_disabled' };
  await open(); await panel.locator('summary').click();
  await panel.getByText(/未绑定的 Key 已停用/).waitFor();
  assert.match(await panel.innerText(), /密钥 1（#2）/);
  await close();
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
  return ['fingerprint preview, explicit paid test, status refresh, independent enable/disable/release',
    'ID-only folding, ambiguous account badges, pagination, session and route cleanup',
    'controlled select-all on desktop/mobile, selected test key and virtualized/ambiguous list fallbacks'];
};
