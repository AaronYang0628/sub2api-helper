'use strict';
const assert = require('node:assert/strict');

// No scheduled test is run: the browser reads only the original site's plan list.
module.exports = async function heartbeat({ browser, origin, directory }) {
  const page = await browser.newPage({ viewport: { width: 1280, height: 820 } });
  const errors = [], reads = [], other = [];
  page.on('pageerror', error => errors.push(error.message));
  page.setDefaultTimeout(8000);
  const mark = id => page.locator(`tr[data-row-id="${id}"] .helper-native-plan-heartbeat`);
  const frames = () => page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  const plan = (id, enabled, model = 'test-model') => ({ id: id * 10, account_id: id, enabled, model_id: model });
  const answers = new Map([
    [1, [plan(1, true), { ...plan(1, true, 'second'), id: 11 }, { ...plan(1, false, 'off'), id: 12 }]],
    [2, [plan(2, true, 'name<svg onload=alert(1)>')]],
    [3, [plan(3, false)]], [4, [plan(44, true)]], [5, [plan(5, 'true')]], [6, null],
  ]);
  let unfreeze, pending;
  const hold = new Promise(resolve => { unfreeze = resolve; });
  const started = new Promise(resolve => { pending = resolve; });
  try {
    await page.route('**/_helper/api/accounts/schedule-summaries?*', route => route.fulfill({ json: { items: [
      { account_id: 1, mode: 'window', start: '12:00', end: '20:00', weekdays: [1], timezone: 'UTC',
        fingerprint: { enabled: true, isolated: false } },
    ] } }));
    await page.route('**/api/v1/**', async route => {
      const request = route.request();
      const match = new URL(request.url()).pathname.match(/^\/api\/v1\/admin\/accounts\/(\d+)\/scheduled-test-plans$/);
      if (!match) { other.push(request.url()); return route.abort(); }
      const id = Number(match[1]);
      reads.push({ id, method: request.method(), headers: request.headers(), at: Date.now() });
      if (id === 7) { pending(); await hold; }
      if (id === 9) return route.fulfill({ status: 429, headers: { 'Retry-After': '30' }, json: {} });
      const data = answers.has(id) ? answers.get(id) : [plan(id, true)];
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify(id === 2 ? { code: 0, data } : data) });
    });
    await page.goto(origin + '/admin/accounts');
    await mark(1).waitFor(); await mark(2).waitFor();
    assert(await mark(1).evaluate(n => n.previousElementSibling.matches('.helper-native-plan-fingerprint') &&
      n.previousElementSibling.previousElementSibling.matches('.helper-native-plan-alarm')));
    assert(await mark(2).evaluate(n => n.previousElementSibling.matches('span.font-medium')));
    assert.equal(await page.locator('tr[data-row-id="2"] [data-helper-native-action].helper-native-plan').count(), 0);
    await mark(1).hover();
    const tip = page.locator('.helper-native-plan-tip');
    await tip.getByText('原站定时测试已启用').waitFor();
    assert.match(await tip.innerText(), /已启用 2 个计划 · test-model、second/);
    assert.match(await tip.innerText(), /不代表测试通过/);
    await page.screenshot({ path: `${directory}/heartbeat.png` });
    await mark(2).click(); await tip.getByText(/name<svg/).waitFor();
    assert.equal(await tip.locator('svg').count(), 0);
    assert.equal(await page.locator('.helper-native-dialog').count(), 0);
    await page.keyboard.press('Escape'); await tip.waitFor({ state: 'hidden' });
    await page.evaluate(() => { fixture.render(); window.dispatchEvent(new Event('blur')); window.dispatchEvent(new Event('focus')); });
    await mark(2).waitFor();
    await page.setViewportSize({ width: 390, height: 844 });
    await page.evaluate(() => document.documentElement.classList.add('dark'));
    const mobile = page.locator('[data-field="name"] .helper-native-plan-heartbeat');
    await mobile.nth(1).waitFor();
    assert(await mobile.first().evaluate(n => n.getBoundingClientRect().right <= innerWidth));
    await page.setViewportSize({ width: 1280, height: 820 });
    await mark(1).waitFor();
    assert.deepEqual(reads.map(r => r.id), [1, 2], 'rerenders, foreground and responsive layout reuse the cache');
    assert(reads[1].at - reads[0].at >= 350, 'plan reads are paced, not fanned out together');
    // Closing the native editor re-reads the selected account, never the full table.
    await page.locator('tr[data-row-id="2"]').getByRole('button', { name: '更多' }).click();
    await page.evaluate(() => document.body.insertAdjacentHTML('beforeend',
      '<div class="modal-overlay" role="dialog"><div class="modal-header"><h3 class="modal-title">定时测试</h3></div></div>'));
    await frames(); answers.set(2, []);
    const updated = page.waitForResponse(r => r.url().endsWith('/2/scheduled-test-plans'));
    await page.evaluate(() => document.querySelector('.modal-overlay').remove());
    await (await updated).finished();
    await mark(2).waitFor({ state: 'detached' });
    assert.deepEqual(reads.map(r => r.id), [1, 2, 2]);
    await page.evaluate(() => fixture.rows([3, 4, 5, 6, 7, ...Array.from({ length: 40 }, (_, i) => i + 20)]));
    await Promise.race([started, page.waitForTimeout(7000).then(() => { throw Error('no held plan request'); })]);
    assert.deepEqual(reads.slice(-5).map(r => r.id), [3, 4, 5, 6, 7]);
    for (const id of [3, 4, 5, 6]) assert.equal(await mark(id).count(), 0, 'disabled, wrong owner, malformed or empty');
    assert(!reads.some(r => r.id === 59), 'offscreen rows do not trigger reads');
    await page.evaluate(() => fixture.rows([8])); unfreeze(); await mark(8).waitFor();
    assert.equal(await mark(7).count(), 0);
    const limited = page.waitForResponse(r => r.url().includes('/9/scheduled-test-plans') && r.status() === 429);
    await page.evaluate(() => fixture.recycle(9));
    await mark(9).waitFor({ state: 'detached' });
    await limited;
    await page.evaluate(() => fixture.rows([10, 11])); await page.waitForTimeout(750);
    assert.equal(reads.at(-1).id, 9, 'a throttled plan read suspends the queue');
    assert(reads.every(r => r.method === 'GET' && r.headers.authorization === 'Bearer fixture-admin-jwt' && !r.headers['x-api-key'] && !r.headers.cookie));
    assert.deepEqual(other, [], 'no result, test, model or write API');
    assert.deepEqual(errors, []);
  } finally { unfreeze(); await page.close(); }
};
