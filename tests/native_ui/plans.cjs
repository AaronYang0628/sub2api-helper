/* Account plan marks. Runs from tests/native_ui/test.cjs against its fixture server. An account run
 * by one valid, enabled plan gets a clock right after the site's own sync button, and its 定时 action
 * in the enabled colors; the marks come from GET /accounts/schedule-summaries, one read for the rows
 * shown. Every account, plan and answer here is synthetic, and nothing is written but the saves the
 * dialog makes itself. */
'use strict';
const assert = require('node:assert/strict');
const path = require('node:path');

module.exports = async function plans({ page, directory, calls, api, schedules, dialog }) {
  const SYNC = '同步并保存上游分组名称与备注', SYNC_EN = 'Sync and save upstream group name and notes';
  const SUMMARY = '/_helper/api/accounts/schedule-summaries';
  const row = id => page.locator(`tr[data-row-id="${id}"]`);
  const alarm = id => row(id).locator('.helper-native-plan-alarm');
  const action = id => row(id).locator('[data-helper-native-action="accounts"]');
  const sync = (id, label = SYNC) => row(id).locator(`button[title="${label}"]`);
  const clocks = page.locator('.helper-native-plan-alarm');
  const colored = page.locator('[data-helper-native-action="accounts"].helper-native-plan');
  const retry = page.locator('[data-helper-native-unavailable]');
  const tip = page.locator('.helper-native-plan-tip');
  const frames = () => page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
  const nudge = async () => { await page.evaluate(() => { const span = document.createElement('span'); document.body.append(span); span.remove(); }); await frames(); }; // one more look at the page
  const reads = from => calls.slice(from).filter(call => call.path.startsWith(SUMMARY)).map(call => call.path.slice(SUMMARY.length + 1));
  const writes = from => calls.slice(from).filter(call => call.method === 'PUT').length;
  const shut = async () => { await dialog.getByRole('button', { name: '关闭', exact: true }).first().click(); await dialog.waitFor({ state: 'detached' }); };
  const nextRead = () => page.waitForResponse(response => new URL(response.url()).pathname === SUMMARY);
  const settle = async pending => { await (await pending).finished(); await frames(); await frames(); };
  // Reads the server holds back, so that the test chooses which answer comes first.
  const parked = async count => {
    for (const end = Date.now() + 5000; api.parked.length < count && Date.now() < end;) await new Promise(done => setTimeout(done, 10));
    assert.equal(api.parked.length, count, `${count} read(s) wait for the test`);
  };
  const shown = () => page.evaluate(() => {
    const name = node => node.getAttribute('title');
    return {
      clocks: [...document.querySelectorAll('.helper-native-plan-alarm')].map(node => [node.closest('tr[data-row-id]').dataset.rowId, name(node)]),
      colored: [...document.querySelectorAll('[data-helper-native-action="accounts"].helper-native-plan')].map(node => [node.closest('tr[data-row-id]').dataset.rowId, name(node)]),
      actions: document.querySelectorAll('[data-helper-native-action="accounts"]').length,
      page: document.documentElement.scrollWidth <= document.documentElement.clientWidth,
    };
  });
  const stateOf = (id, text) => ({ clocks: [[String(id), `定时已启用 · ${text}`]], colored: [[String(id), `账号定时设置（已启用） · ${text}`]], actions: 2, page: true });
  const own = (name, window) => `独立计划${name ? `：${name}` : ''} · ${window}`;
  const WINDOW = { mode: 'window', name: '夜间自检', start: '23:00', end: '09:00', timezone: 'Asia/Shanghai', weekdays: [4] };
  const RULE = { mode: 'rule', schedule_id: 10 };
  const ruleText = '共享规则：夜间共享规则 · 每天 23:00 开启、次日 09:00 关闭（America/New_York）';

  /* ---- The clock follows the site's own button --------------------------------------------------- */
  schedules.clear(); schedules.set(1, WINDOW);
  const first = calls.length;
  await page.evaluate(() => { fixture.syncClicks = 0; fixture.route('accounts'); });
  await alarm(1).waitFor(); await frames();
  const text = own('夜间自检', '周五 23:00 开启、次日 09:00 关闭（Asia/Shanghai）');
  assert.deepEqual(reads(first), ['account_id=1&account_id=2'], 'one read covers the rows the list shows');
  assert.deepEqual(await shown(), { ...stateOf(1, text), actions: 2 }, 'an account with a plan of its own: the clock and the action both say so, the other row says nothing');
  const placed = await page.evaluate(() => {
    const alarm = document.querySelector('.helper-native-plan-alarm'), site = alarm.previousElementSibling, name = site.previousElementSibling, line = site.parentElement;
    const box = node => { const r = node.getBoundingClientRect(); return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, middle: (r.top + r.bottom) / 2 }; };
    const hit = node => { const r = node.getBoundingClientRect(), at = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2); return at === node || node.contains(at); };
    return { site: site.tagName === 'BUTTON' && site.getAttribute('aria-label') === site.title && site.title === '同步并保存上游分组名称与备注', next: site.nextElementSibling === alarm,
      line: line.classList.contains('items-center') && name.parentElement === line && alarm.parentElement === line, cell: alarm.closest('td') === site.closest('td'),
      icon: alarm.querySelector('svg[aria-hidden="true"]') !== null && alarm.children.length === 1, text: alarm.textContent, focusable: alarm.tabIndex === 0 && alarm.tagName === 'BUTTON',
      alarm: box(alarm), site: box(site), name: box(name), hitSite: hit(site), hitAlarm: hit(alarm) };
  });
  assert.equal(placed.site && placed.next && placed.line && placed.cell, true, 'the clock is the next element after the site\'s own sync button, on the name line');
  assert.equal(placed.icon && placed.focusable && placed.text === '', true, 'an icon button with a name for assistive technology, and no text of its own');
  assert.equal(placed.alarm.left >= placed.site.right && placed.name.right <= placed.site.left, true, 'each takes its own place: nothing covers the name or the site\'s button');
  assert.equal(Math.abs(placed.alarm.middle - placed.site.middle) < 1, true, 'the clock sits on the line of the site\'s button');
  assert.equal(placed.hitSite && placed.hitAlarm, true, 'the clock and the site\'s button are both reached at their centres');

  // Resting a pointer on the clock shows the plan; the note leaves the row's buttons free.
  await alarm(1).hover();
  await tip.waitFor({ state: 'visible' });
  assert.equal(await tip.innerText(), `定时已启用\n${text}\n有有效的定时计划，不代表此刻正在调度。`);
  const note = await tip.boundingBox(), clock = await alarm(1).boundingBox();
  assert.equal(note.y >= clock.y + clock.height, true, 'the note is under the clock, not over the buttons beside it');
  assert.equal(await page.evaluate(() => document.querySelector('.helper-native-plan-tip').getBoundingClientRect().right <= innerWidth && document.documentElement.scrollWidth <= document.documentElement.clientWidth), true, 'the note stays inside the window and adds no horizontal scroll');
  assert.equal(await sync(1).evaluate(node => { const r = node.getBoundingClientRect(); return node.contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2)); }), true, 'with the note shown the site\'s button is still reached');
  assert.equal(await alarm(1).getAttribute('title'), null, 'the native title stands aside while the same text is shown');
  await page.screenshot({ path: path.join(directory, 'account-plan-note.png'), fullPage: true });
  await page.mouse.move(note.x + note.width / 2, note.y + note.height / 2); await page.waitForTimeout(250);
  assert.equal(await tip.isVisible(), true, 'the pointer may rest on the note itself');
  // A keyboard reaches it from the site's own button with one Tab; Escape closes the note and keeps the focus.
  await page.mouse.move(0, 0); await tip.waitFor({ state: 'hidden' });
  assert.equal(await alarm(1).getAttribute('title'), `定时已启用 · ${text}`, 'the title is back when the note is gone');
  await sync(1).focus(); await page.keyboard.press('Tab');
  assert.equal(await alarm(1).evaluate(node => node === document.activeElement), true, 'one Tab after the site\'s button');
  await tip.waitFor({ state: 'visible' });
  await page.screenshot({ path: path.join(directory, 'account-plan-keyboard.png'), fullPage: true });
  await page.keyboard.press('Escape'); await tip.waitFor({ state: 'hidden' });
  assert.equal(await alarm(1).evaluate(node => node === document.activeElement), true, 'Escape closes the note and leaves the focus on the clock');
  await page.keyboard.press('Shift+Tab'); await page.keyboard.press('Tab'); await tip.waitFor({ state: 'visible' });
  await page.keyboard.press('Tab'); await tip.waitFor({ state: 'hidden' });
  // The site's own button keeps doing what it did, and opens nothing of the Helper's.
  await sync(1).click();
  assert.equal(await page.evaluate(() => fixture.syncClicks), 1, 'the site\'s sync button is not intercepted');
  assert.equal(await dialog.count(), 0, 'clicking the site\'s button opens no Helper dialog');

  /* ---- The enabled colors in light and dark ------------------------------------------------------ */
  const colors = () => page.evaluate(() => {
    const read = node => { const style = getComputedStyle(node); return [style.backgroundColor, style.color]; };
    return { alarm: read(document.querySelector('.helper-native-plan-alarm')), action: read(document.querySelector('[data-helper-native-action="accounts"].helper-native-plan')), plain: read(document.querySelector('[data-helper-native-action="accounts"]:not(.helper-native-plan)')) };
  });
  // The action keeps the site's own 150 ms color transition; the clock answers at once.
  const actionSettled = expected => page.waitForFunction(expected => {
    const style = getComputedStyle(document.querySelector('[data-helper-native-action="accounts"].helper-native-plan'));
    return style.backgroundColor === expected[0] && style.color === expected[1];
  }, expected).then(() => colors());
  const light = await colors();
  assert.deepEqual(light.alarm, ['rgb(204, 251, 241)', 'rgb(15, 118, 110)'], 'light: a light teal ground with a dark teal icon');
  assert.deepEqual(light.action, light.alarm, 'the 定时 action takes the same enabled colors');
  assert.notDeepEqual(light.plain, light.action, 'an action without a plan keeps the plain look');
  await page.mouse.move(0, 0);
  await action(1).hover();
  assert.deepEqual((await actionSettled(['rgb(153, 246, 228)', 'rgb(17, 94, 89)'])).action, ['rgb(153, 246, 228)', 'rgb(17, 94, 89)'], 'resting on the action keeps it teal, one step darker');
  await alarm(1).hover();
  assert.deepEqual((await colors()).alarm, ['rgb(153, 246, 228)', 'rgb(17, 94, 89)'], 'and so does the clock');
  await tip.waitFor({ state: 'visible' });
  assert((await tip.innerText()).includes(text), 'the action shows the same note');
  await page.mouse.move(0, 0); await tip.waitFor({ state: 'hidden' });
  await actionSettled(['rgb(204, 251, 241)', 'rgb(15, 118, 110)']);
  await page.evaluate(() => document.documentElement.classList.add('dark'));
  const dark = await actionSettled(['rgba(20, 184, 166, 0.18)', 'rgb(94, 234, 212)']);
  assert.deepEqual(dark.alarm, ['rgba(20, 184, 166, 0.18)', 'rgb(94, 234, 212)'], 'dark: a translucent teal ground with a light teal icon');
  assert.deepEqual(dark.action, dark.alarm, 'the action follows into the dark colors');
  assert.notDeepEqual(dark.plain, dark.action, 'and an action without a plan still looks plain');
  await alarm(1).hover(); await tip.waitFor({ state: 'visible' });
  assert.deepEqual((await colors()).alarm, ['rgba(20, 184, 166, 0.3)', 'rgb(153, 246, 228)'], 'resting on it in the dark');
  await page.screenshot({ path: path.join(directory, 'account-plan-dark.png'), fullPage: true });
  await page.mouse.move(0, 0); await tip.waitFor({ state: 'hidden' });
  await page.evaluate(() => document.documentElement.classList.remove('dark'));

  /* ---- Leaving a shared rule or restoring all-day takes the mark off at once ----------------------- */
  const leave = async () => {
    await page.evaluate(() => fixture.route('users'));
    await page.locator('[data-helper-native-action="users"]').first().waitFor();
    assert.equal(await clocks.count(), 0, 'leaving the account list takes every clock with it');
    assert.equal(await colored.count(), 0, 'and the enabled color of its actions');
    assert.equal(await tip.isVisible(), false, 'the note is closed');
  };
  const returned = async () => { const read = nextRead(); await page.evaluate(() => fixture.route('accounts')); await settle(read); };
  schedules.set(1, RULE);
  await leave(); await returned();
  assert.deepEqual(await shown(), { ...stateOf(1, ruleText), actions: 2 }, 'coming back to the list reads it again, and finds what changed elsewhere');
  await alarm(1).click();
  await dialog.locator('[data-helper-shared-schedule="10"]').waitFor();
  let from = calls.length;
  api.hold = true; // the read after the save waits: what is off is off before any answer
  await dialog.getByRole('button', { name: '仅将此账号移出规则并改为全天', exact: true }).click();
  await dialog.getByText(/已将 示例账号 1 从「夜间共享规则」移出并设为全天运行/).waitFor();
  await frames();
  assert.deepEqual(await shown(), { clocks: [], colored: [], actions: 2, page: true }, 'the clock and the color go with the save, before the row is read again');
  await parked(1); api.release();
  assert.deepEqual(reads(from), ['account_id=1'], 'the saved row alone is read again, once, and only read');
  assert.equal(writes(from), 1);
  await shut();
  api.hold = false;
  // A window of its own puts it back; all-day takes it off again.
  await action(1).click();
  await dialog.getByText('全天（未接管）', { exact: true }).waitFor();
  await dialog.locator('[name="mode"][value="window"]').check();
  await dialog.getByRole('button', { name: '保存设置', exact: true }).click();
  await alarm(1).waitFor();
  assert.equal((await shown()).clocks[0][1], `定时已启用 · ${own('账号 #1 定时调度', '每天 23:00 开启、次日 09:00 关闭（America/New_York）')}`);
  await shut();
  await action(1).click();
  await dialog.getByText('全天运行', { exact: true }).waitFor();
  await dialog.locator('[name="mode"][value="all_day"]').check();
  from = calls.length;
  await dialog.getByRole('button', { name: '保存设置', exact: true }).click();
  await dialog.getByText(/设置已保存/).waitFor(); await frames();
  assert.equal(await alarm(1).count(), 0, 'all-day is saved: the clock is gone at once');
  assert.equal(await action(1).evaluate(node => node.classList.contains('helper-native-plan') || node.title !== '账号定时设置'), false, 'and the action is plain again');
  assert.equal(writes(from), 1);
  await shut();

  /* ---- Where the site has no sync button of its own, the action alone is colored -------------------- */
  schedules.set(2, { mode: 'window', name: '接力时段', start: '06:30', end: '18:15', timezone: 'Europe/Berlin', weekdays: [0, 1, 2, 3, 4] });
  schedules.set(1, RULE);
  await leave(); await returned();
  const relay = own('接力时段', '周一、周二、周三、周四、周五 06:30 开启、18:15 关闭（Europe/Berlin）');
  assert.deepEqual(await shown(), { clocks: [['1', `定时已启用 · ${ruleText}`]], colored: [['1', `账号定时设置（已启用） · ${ruleText}`], ['2', `账号定时设置（已启用） · ${relay}`]], actions: 2, page: true }, 'without the site\'s button nothing is placed by the name; the action alone says it, with the same summary');
  await action(2).hover(); await tip.waitFor({ state: 'visible' });
  assert.equal(await tip.innerText(), `定时已启用\n${relay}\n有有效的定时计划，不代表此刻正在调度。`);
  await page.mouse.move(0, 0); await tip.waitFor({ state: 'hidden' });
  // Two such buttons in one row are no place to guess between.
  await page.evaluate(() => fixture.sync(2, 2)); await frames();
  assert.equal(await row(2).locator('.helper-native-plan-alarm').count(), 0, 'two candidate buttons: no clock');
  assert.equal(await action(2).evaluate(node => node.classList.contains('helper-native-plan')), true, 'the action still says it');
  // The English words place it just the same.
  await page.evaluate(() => fixture.sync(2, 1, 'en')); await frames();
  assert.equal(await sync(2, SYNC_EN).evaluate(node => node.nextElementSibling?.classList.contains('helper-native-plan-alarm')), true, 'after the English button as well');
  await page.evaluate(() => fixture.sync(2, 0)); await frames();
  assert.equal(await row(2).locator('.helper-native-plan-alarm').count(), 0, 'and nowhere once the button is gone');

  /* ---- One read for the rows shown; redraws and skipped pages ask for nothing ----------------------- */
  schedules.clear(); schedules.set(1, WINDOW); schedules.set(2, RULE);
  await page.evaluate(() => fixture.rows([1, 2])); await frames();
  assert.equal(await alarm(1).count(), 1, 'nothing new to read: what is shown stays');
  from = calls.length;
  api.hold = true;
  await page.evaluate(() => fixture.rows([3, 4])); await parked(1);
  await page.evaluate(() => fixture.rows([5, 6])); await frames();
  await page.evaluate(() => fixture.rows([7, 8])); await frames();
  assert.equal(api.parked.length, 1, 'one read at a time: pages turned while it is out wait for it');
  api.release(); await parked(1);
  assert.deepEqual(reads(from), ['account_id=3&account_id=4', 'account_id=7&account_id=8'], 'the page that is left is not read');
  api.hold = false; api.release(); await frames(); await frames();
  from = calls.length;
  for (let n = 0; n < 4; n++) { await page.evaluate(() => fixture.render()); await frames(); }
  await page.waitForTimeout(300);
  assert.equal(reads(from).length, 0, 'drawing the same rows again reads nothing, and nothing is polled');
  const ids = Array.from({ length: 101 }, (_, n) => n + 10);
  from = calls.length;
  await page.evaluate(ids => fixture.rows(ids), ids);
  for (const end = Date.now() + 5000; reads(from).length < 2 && Date.now() < end;) await new Promise(done => setTimeout(done, 10));
  assert.deepEqual(reads(from).map(read => read.split('&').length), [100, 1], 'a long list is read hundred accounts at a time');
  await frames(); await frames();

  /* ---- An answer that is late marks nothing ------------------------------------------------------ */
  // A read left behind is given up on.
  const cancelled = [];
  const onFailed = request => { if (new URL(request.url()).pathname === SUMMARY) cancelled.push(request.failure()?.errorText); };
  page.on('requestfailed', onFailed);
  api.hold = true;
  await page.evaluate(() => fixture.rows([1, 2])); await parked(1);
  await leave();
  api.hold = false; api.release();
  for (const end = Date.now() + 3000; !cancelled.length && Date.now() < end;) await new Promise(done => setTimeout(done, 10));
  page.off('requestfailed', onFailed);
  assert.equal(cancelled.length, 1, 'leaving the list gives up on the read that is out');
  // A transport that cannot give up still answers everything, and leaves the bridge to know by itself
  // that an answer is old. Two reads are out at once only under different addresses: for one address
  // the browser holds a second request back until the first has its answer.
  await page.evaluate(() => {
    const original = window.fetch;
    window.fetch = (input, init) => original(input, init && { ...init, signal: undefined });
    window.fixturePlansFetch = () => { window.fetch = original; };
  });
  const turn = async rows => { await leave(); await page.evaluate(rows => { fixture.route('accounts'); fixture.rows(rows); }, rows); await frames(); };
  // Away and back while a read is out: the newer answer stays.
  schedules.clear(); schedules.set(1, RULE);
  api.hold = true;
  await turn([1, 2]); await parked(1);
  schedules.set(1, { mode: 'window', name: '最新的时段', start: '20:00', end: '23:30', timezone: 'Asia/Tokyo', weekdays: [0, 1, 2, 3, 4, 5, 6] });
  await turn([1, 2, 3]); await parked(2);
  api.parked.pop()(); await frames(); await frames();
  const newest = own('最新的时段', '每天 20:00 开启、23:30 关闭（Asia/Tokyo）');
  assert.deepEqual((await shown()).clocks, [['1', `定时已启用 · ${newest}`]], 'the read of the page come back to');
  api.release(); await frames(); await frames();
  assert.deepEqual((await shown()).clocks, [['1', `定时已启用 · ${newest}`]], 'the older answer, coming last, does not put its own state back');
  // An old answer that is a refusal does not turn the page into the retry state either.
  api.hold = true;
  await turn([1, 2]); await parked(1);
  schedules.set(1, WINDOW);
  await turn([1, 2, 3]); await parked(2);
  api.parked.pop()(); await frames(); await frames();
  assert.equal(await alarm(1).count(), 1, 'read again after coming back');
  api.fail = 403; api.release(); await frames(); await frames();
  assert.equal(await alarm(1).count(), 1, 'a refusal from a read that was left behind changes nothing');
  assert.equal(await retry.count(), 0, 'and does not make the page out to be disconnected');
  // Another identity: what the first one asked for is not the second one's answer.
  api.hold = true;
  await turn([1, 2]); await parked(1);
  schedules.clear();
  api.hold = false;
  const other = nextRead();
  await page.evaluate(() => { fixture.identity('fixture-admin-two'); fixture.rows([1, 2, 3]); });
  await action(1).waitFor(); await settle(other);
  assert.equal(calls.at(-1).authorization, 'Bearer fixture-admin-two');
  assert.deepEqual(await shown(), { clocks: [], colored: [], actions: 3, page: true }, 'the plan is gone, and the new identity sees that');
  api.release(); await frames(); await frames();
  assert.deepEqual(await shown(), { clocks: [], colored: [], actions: 3, page: true }, 'the first identity\'s late answer marks nothing for the second');
  schedules.set(1, WINDOW);
  const again = nextRead();
  await page.evaluate(() => { fixture.identity('fixture-admin-jwt'); fixture.rows([1, 2]); });
  await settle(again);
  assert.equal(await alarm(1).count(), 1);
  // A row reused for another account: the clock goes at once, and a late answer lands on neither.
  schedules.set(33, RULE);
  api.hold = true;
  await page.evaluate(() => fixture.recycle(33)); await parked(1);
  assert.deepEqual(await shown(), { clocks: [], colored: [], actions: 2, page: true }, 'the row shows another account now: nothing of the one before is left');
  await page.evaluate(() => fixture.recycle(1));
  api.release(); await frames(); await frames();
  assert.equal(await row(1).locator('.helper-native-plan-alarm').count(), 0, 'an answer about the account the row showed a moment ago marks nothing');
  api.hold = false; api.release();
  await page.evaluate(() => { fixturePlansFetch(); fixture.rows([1, 2]); });
  schedules.clear();
  await leave(); await returned();
  assert.deepEqual(await shown(), { clocks: [], colored: [], actions: 2, page: true });

  /* ---- Any answer to a save reads the row again, and the save is never repeated -------------------- */
  api.persistThenFail = true;
  from = calls.length;
  await action(1).click();
  await dialog.getByText('全天（未接管）', { exact: true }).waitFor();
  await dialog.locator('[name="mode"][value="window"]').check();
  await dialog.getByRole('button', { name: '保存设置', exact: true }).click();
  await dialog.getByText('定时计划已保存，但即时调度状态未确认；请刷新检查执行结果', { exact: true }).waitFor();
  await alarm(1).waitFor();
  assert.equal(writes(from), 1, 'the Helper kept the plan but answered 502: the save is not tried again');
  assert.deepEqual(reads(from), ['account_id=1'], 'the row is read to find out what became of it');
  assert.equal(schedules.get(1).mode, 'window');
  assert.equal((await shown()).clocks[0][1], `定时已启用 · ${own('账号 #1 定时调度', '每天 23:00 开启、次日 09:00 关闭（America/New_York）')}`, 'what was kept is marked, from the read and not from the error');
  assert.equal(await dialog.getByRole('button', { name: '保存设置', exact: true }).isEnabled(), true, 'the form stays for the administrator to decide what to do');
  await dialog.getByRole('button', { name: '取消', exact: true }).click(); await dialog.waitFor({ state: 'detached' });
  // A save that is refused outright is written once too, and the row is read to confirm nothing was kept.
  schedules.delete(1);
  await leave(); await returned();
  api.refuseSave = true;
  from = calls.length;
  await action(1).click();
  await dialog.getByText('全天（未接管）', { exact: true }).waitFor();
  await dialog.locator('[name="mode"][value="window"]').check();
  await dialog.getByRole('button', { name: '保存设置', exact: true }).click();
  await dialog.getByText('其他计划正在管理', { exact: true }).waitFor();
  await alarm(1).waitFor({ state: 'detached' }); await frames();
  assert.equal(writes(from), 1, 'a refused save is not tried again either');
  assert.deepEqual(reads(from), ['account_id=1'], 'and the row is read again all the same');
  assert.deepEqual(await shown(), { clocks: [], colored: [], actions: 2, page: true }, 'nothing was kept, and nothing is marked');
  assert.equal(schedules.has(1), false);
  await dialog.getByRole('button', { name: '取消', exact: true }).click(); await dialog.waitFor({ state: 'detached' });
  from = calls.length;
  await action(2).click();
  await dialog.getByText('该账号已由其他定时计划管理', { exact: true }).waitFor();
  assert.equal(writes(from), 0, 'opening a dialog writes nothing');
  await shut();

  /* ---- No answer, a broken answer: no mark, and the site's own list as it was -------------------- */
  schedules.set(1, WINDOW);
  api.fail = 503;
  { const read = nextRead(); await leave(); await page.evaluate(() => fixture.route('accounts')); assert.equal((await read).status(), 503); await frames(); await frames(); }
  assert.deepEqual(await shown(), { clocks: [], colored: [], actions: 2, page: true }, 'a read that failed marks nothing, and leaves the actions alone');
  assert.equal(await retry.count(), 0, 'a row mark is not worth a retry banner');
  from = calls.length; await page.waitForTimeout(300);
  assert.equal(reads(from).length, 0, 'a failed read is not tried again on its own');
  await page.evaluate(() => fixture.rows([3])); await frames(); await frames(); await page.evaluate(() => fixture.rows([1, 2]));
  await alarm(1).waitFor(); // the next time the rows are asked for
  for (const shape of [
    { account_id: 1, mode: 'window', name: '缺时间', start: '25:00', end: '09:00', timezone: 'Asia/Shanghai', weekdays: [0] },
    { account_id: 1, mode: 'all_day', name: '全天', start: '23:00', end: '09:00', timezone: 'Asia/Shanghai', weekdays: [0] },
    { account_id: 1, mode: 'window', name: '没有星期', start: '23:00', end: '09:00', timezone: 'Asia/Shanghai', weekdays: [] },
    { account_id: 1, mode: 'window', name: '没有时区', start: '23:00', end: '09:00', timezone: '', weekdays: [0] },
  ]) {
    api.shape = shape;
    await leave(); await returned();
    assert.deepEqual(await shown(), { clocks: [], colored: [], actions: 2, page: true }, `an unusable summary is no summary: ${shape.name}`);
  }
  // What an answer says about an account that was not asked for is not taken for an answer.
  api.extra = { account_id: 2, mode: 'window', name: '别的账号', start: '23:00', end: '09:00', timezone: 'Asia/Shanghai', weekdays: [0] };
  const solo = nextRead();
  await leave(); await page.evaluate(() => { fixture.route('accounts'); fixture.rows([1]); }); await settle(solo);
  assert.deepEqual((await shown()).clocks, [['1', `定时已启用 · ${text}`]], 'the account asked for is marked');
  const second = nextRead();
  await page.evaluate(() => fixture.rows([1, 2])); await settle(second);
  assert.equal(new URL((await second).url()).search, '?account_id=2', 'the other account is still asked about itself');
  assert.deepEqual(await shown(), stateOf(1, text), 'and what the answer said about it for free is not shown');

  /* ---- A row whose ID might be a row number gets no mark ---------------------------------------- */
  // DataTable names a row by its row number when the account has no ID: the mark asks the ID column then.
  const idShown = text => page.evaluate(text => {
    const row = document.querySelector('tr[data-row-id="1"]'), column = [...row.closest('table').tHead.rows[0].cells].findIndex(cell => cell.textContent.trim() === 'ID');
    row.dataset.index = row.dataset.rowId; row.cells[column].textContent = text;
  }, text);
  await idShown('#1'); await nudge();
  assert.equal(await alarm(1).count(), 1, 'the row number equals the ID, and the ID column shows that account: marked');
  await idShown('#7'); await nudge();
  assert.deepEqual(await shown(), { clocks: [], colored: [], actions: 2, page: true }, 'the ID column shows another account: no mark, and the action stays');
  await page.evaluate(() => { const row = document.querySelector('tr[data-row-id="1"]'); [...row.closest('table').tHead.rows[0].cells].find(cell => cell.textContent.trim() === 'ID').textContent = ''; }); await nudge();
  assert.deepEqual(await shown(), { clocks: [], colored: [], actions: 2, page: true }, 'no ID column to tell by: no mark');
  await page.evaluate(() => { document.querySelector('tr[data-row-id="1"]').dataset.index = '0'; document.querySelector('thead th').textContent = 'ID'; }); await nudge();
  assert.equal(await alarm(1).count(), 1);

  /* ---- Narrow screens: cards with a visible ID --------------------------------------------------- */
  schedules.set(33, RULE);
  await page.evaluate(() => fixture.rows([1, 33]));
  { const read = nextRead(); await page.evaluate(() => fixture.rows([33, 1])); await settle(read); }
  await page.setViewportSize({ width: 390, height: 844 }); await frames(); await frames();
  const card = await page.evaluate(() => {
    const alarm = document.querySelector('.helper-native-plan-alarm'), site = alarm.previousElementSibling, field = alarm.closest('[data-field]');
    const r = alarm.getBoundingClientRect();
    return { field: field?.dataset.field, site: site?.title === '同步并保存上游分组名称与备注', next: site?.nextElementSibling === alarm, inside: r.left >= 0 && r.right <= innerWidth && r.width > 0,
      page: document.documentElement.scrollWidth <= document.documentElement.clientWidth, clocks: document.querySelectorAll('.helper-native-plan-alarm').length };
  });
  assert.deepEqual(card, { field: 'name', site: true, next: true, inside: true, page: true, clocks: 2 }, 'on a card the clock follows the same button in the name field, inside the window');
  await page.screenshot({ path: path.join(directory, 'account-plan-mobile.png'), fullPage: true });
  await page.evaluate(() => fixture.mobileID(false)); await frames(); await frames();
  assert.equal(await clocks.count(), 0, 'a card without a visible ID is not guessed at');
  await page.evaluate(() => { fixture.mobileID(true); fixture.rows([1, 2]); }); await frames();
  await page.setViewportSize({ width: 1440, height: 1100 }); await frames(); await frames();
  await page.evaluate(() => { fixture.sync(1, 1); fixture.sync(2, 0); }); await frames();
  schedules.delete(33);
  return [
    'clock right after the site\'s own sync button, on the name line',
    'site sync button not intercepted',
    'note on hover and on keyboard focus, with rule, next-day end and timezone',
    'Escape closes the note and keeps the focus',
    'enabled colors in light and dark',
    'leaving a shared rule or saving all-day takes the mark off at once',
    'no sync button or an ambiguous one: the 定时 action alone is colored with the same summary',
    'coming back to the list reads it again',
    'one read for the rows shown, coalesced and never polled',
    'late answers mark nothing: leaving, paging back, another identity, a reused row, an old refusal',
    'any answer to a save (502 after keeping it, or a refusal) writes once and reads the row again',
    'a failed or unusable read marks nothing and changes nothing',
    'a row number that could be an ID gets no mark',
    'narrow cards with a visible ID',
  ];
};
