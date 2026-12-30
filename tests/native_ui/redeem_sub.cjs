/* Offline RedeemView.vue and AppLayout.vue regression. Run with node tests/native_ui/redeem_sub.cjs. */
'use strict';
const assert = require('node:assert/strict');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { createRequire } = require('node:module');
const root = path.resolve(__dirname, '../..');
const requireDependency = createRequire(path.join(root, 'ui/package.json'));
const { chromium } = requireDependency(process.env.HELPER_PLAYWRIGHT_PATH || 'playwright-core');
const origin = 'https://native.test';
const native = '/_helper/api/native/';
const exchange = native + 'subscription-exchange/';
const pending = native + 'rewards/pending';
const html = `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><link rel="icon" href="data:,">
<link rel="stylesheet" href="/upstream.css"><link rel="stylesheet" href="/_helper/native.css">
<script src="/_helper/native.js" defer></script></head>
<body><div id="app"><div class="min-h-screen"><aside class="sidebar w-64 -translate-x-full lg:translate-x-0"></aside>
<div class="relative min-h-screen lg:ml-64"><header class="glass sticky top-0"></header>
<main class="p-4"><div class="mx-auto max-w-2xl space-y-6">
  <div class="card"><div class="p-6"><form class="space-y-5">
    <div><label for="code" class="input-label">兑换码</label>
      <div class="relative mt-1"><input id="code" class="input py-3 pl-12 text-lg" type="text" required></div>
      <p class="input-hint">请输入兑换码</p></div>
    <button type="submit" disabled class="btn btn-primary w-full py-3">
      <svg class="h-5 w-5 mr-2" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><circle cx="12" cy="12" r="9"/></svg>兑换
    </button>
  </form></div></div>
</div></main></div></div></div></body></html>`;
const offer = { id: 'month', title: '标准月卡', group_name: '标准订阅组', group_id: 7, platform: 'platform',
  validity_days: 30, price: '20.50', daily_limit_usd: 3, weekly_limit_usd: null, monthly_limit_usd: 60,
  description: '仅限本组 <img src=x> ' + 'LongPlanDetails'.repeat(6), subscription_status: 'none', current_expires_at: null, will_reset: false };
const active = { ...offer, title: '续订月卡', id: 'active', group_id: 8, group_name: '订阅组二', subscription_status: 'active',
  current_expires_at: '2030-02-08T10:22:00Z', will_reset: true };
const offers = [offer, active, { ...offer, id: 'paused', title: '暂停', subscription_status: 'suspended' },
  { ...offer, id: 'expensive', title: '年卡', subscription_status: 'expired', price: '300.00' }];

(async () => {
  // Use upstream styles, not the Helper console's adapters or a stale generated stylesheet.
  const css = spawnSync(process.execPath, [path.join(root, 'ui/node_modules/tailwindcss/lib/cli.js'),
    '-i', path.join(root, 'ui/upstream.css'), '-c', path.join(root, 'ui/upstream.tailwind.config.js'),
    '--content', [__filename, path.join(root, 'helper/static/native.js')].join(','), '--minify'], { encoding: 'utf8' });
  assert.equal(css.status, 0, css.stderr);
  const browser = await chromium.launch({ executablePath: process.env.HELPER_CHROMIUM_PATH || '/usr/bin/chromium', headless: true,
    args: ['--no-sandbox', '--disable-dev-shm-usage'] });
  try {
    const page = await browser.newPage({ offline: true, locale: 'zh-CN', viewport: { width: 1280, height: 800 } });
    page.setDefaultTimeout(5000);
    await page.clock.install({ time: new Date('2030-02-01T00:00:00Z') });
    const calls = [], errors = [], quotes = new Map();
    const reads = endpoint => calls.filter(c => c.path === endpoint);
    let data = { enabled: false, offers }, offersError = 0, redeemError = 0, claims = [], pendingError = 404;
    page.on('pageerror', error => errors.push(error.message));
    page.on('console', msg => { if (/Content Security Policy/i.test(msg.text())) errors.push(msg.text()); });
    await page.route('**/*', route => {
      const req = route.request(), url = new URL(req.url());
      const { pathname } = url;
      if (url.origin !== origin) { errors.push('External request'); return route.abort(); }
      if (pathname === '/redeem' || pathname === '/dashboard') return route.fulfill({ body: html, contentType: 'text/html',
        headers: { 'Content-Security-Policy': "default-src 'self'; style-src 'self'; img-src 'self' data:" } });
      if (pathname === '/upstream.css') return route.fulfill({ body: css.stdout, contentType: 'text/css' });
      if (['/_helper/native.js', '/_helper/native.css'].includes(pathname)) return route.fulfill({ path: path.join(root, 'helper/static', path.basename(pathname)) });
      const headers = req.headers(), body = req.postDataJSON();
      calls.push({ path: pathname, method: req.method(), body, authorization: headers.authorization, ui: headers['x-admin-ui-request'], locale: headers['x-locale'] });
      const fail = (status, detail) => route.fulfill({ status, json: { detail } });
      if (pathname === '/_helper/api/session/revoke') return route.fulfill({ status: 204 });
      if (pathname === native + 'campaigns') return route.fulfill({ json: { now: '2030-02-01T00:00:00Z', items: [] } });
      if (pathname === pending) return pendingError ? fail(pendingError, 'not found') : route.fulfill({ json: { claims, claim_ttl_days: 7 } });
      if (pathname === native + 'rewards/claim') {
        const selected = claims.find(item => item.award_id === body.award_id && item.month === body.month);
        if (!selected) return fail(409, '该奖励已领取');
        return route.fulfill({ json: { ok: true, ...selected, forfeited_award_id: claims.find(item => item !== selected)?.award_id || null } });
      }
      if (pathname === exchange + 'offers') return offersError ? fail(offersError, '套餐已下线') : route.fulfill({ json: data });
      if (pathname === exchange + 'quote') {
        const selected = offers.find(offer => offer.id === body.offer_id);
        if (!selected) return fail(409, '套餐配置已变动');
        const quote_token = 'one-time-quote-token-' + (quotes.size + 1);
        const quote = { offer_id: selected.id, group_id: selected.group_id, group_name: selected.group_name, validity_days: 30,
          quote_token, price: selected.price, will_reset: selected.will_reset, current_expires_at: selected.current_expires_at,
          balance_before: '50.00', balance_after: '29.50', expires_at: '2030-02-01T00:05:00Z' };
        quotes.set(quote_token, quote);
        return route.fulfill({ json: quote });
      }
      if (pathname === exchange + 'redeem') {
        const quote = quotes.get(body.quote_token);
        if (!quote || quote.will_reset !== body.confirm_reset) return fail(400, 'Invalid request');
        if (redeemError) return fail(redeemError, redeemError === 409 ? '您的订阅状态已变化，请刷新后重新确认' : '报价已过期，请重新确认');
        return route.fulfill({ json: { ok: true, reset: quote.will_reset, group_name: quote.group_name,
          validity_days: 30, new_expires_at: '2030-03-03T00:00:00Z', new_balance: '29.50' } });
      }
      errors.push('Unexpected ' + pathname); return route.abort();
    });
    const frames = () => page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
    const afterRequest = async (endpoint, action) => {
      const response = page.waitForResponse(origin + endpoint);
      await action(); await (await response).finished(); await frames();
    };
    const identity = name => page.evaluate(name => {
      if (name) localStorage.setItem('auth_token', name); else localStorage.removeItem('auth_token');
      window.dispatchEvent(new StorageEvent('storage', { key: 'auth_token' }));
    }, name);
    const navigate = path => page.evaluate(path => history.pushState({}, '', path), path);
    const wrapper = page.locator('.helper-redeem-sub-wrap'), open = page.getByRole('button', { name: '使用余额兑换订阅' });
    const dialog = page.locator('dialog.helper-subex-dialog'), cards = dialog.locator('.helper-subex-card');
    const confirm = dialog.getByRole('button', { name: '确认使用余额兑换' });
    const consent = dialog.locator('label > input[type="checkbox"]');
    const refresh = dialog.getByRole('button', { name: '完成并刷新页面' });
    const close = dialog.getByRole('button', { name: '关闭', exact: true });
    const size = async () => {
      const a = await page.locator('form button[type="submit"]').boundingBox(), b = await open.boundingBox();
      assert.ok(b.y >= a.y + a.height && Math.abs(a.x - b.x) <= 1 && Math.abs(a.width - b.width) <= 1 && Math.abs(a.height - b.height) <= 2,
        `subscription action mirrors the native button: ${JSON.stringify({ a, b })}`);
    };
    const fits = async modal => assert.ok(await modal.evaluate(node => [document.documentElement, node, ...node.querySelectorAll('.modal-body, .modal-footer, .helper-subex-card, .helper-claim-card')]
      .every(n => n.scrollWidth <= n.clientWidth + 1) && node.getBoundingClientRect().right <= innerWidth && node.getBoundingClientRect().left >= 0));
    await page.goto(origin + '/redeem'); await frames();
    assert.deepEqual(calls, [], 'signed-out pages stay untouched');
    await afterRequest(exchange + 'offers', () => identity('first-member'));
    assert.equal(await wrapper.count(), 0, 'disabled');
    data = { enabled: true, offers: [], balance: '0.00' };
    await afterRequest(exchange + 'offers', () => page.reload());
    assert.equal(await wrapper.count(), 0, 'empty');
    offersError = 409;
    await afterRequest(exchange + 'offers', () => page.reload());
    assert.equal(await wrapper.count(), 0, 'offers unavailable');
    offersError = 0; pendingError = 0;
    data = { enabled: true, balance: '0.00', offers };
    await page.reload(); await open.waitFor();
    assert.equal(await page.locator('.card > .p-6 > form + .mt-3.helper-redeem-sub-wrap > button[type="button"].btn.btn-primary.w-full.py-3.helper-redeem-sub-btn > svg.h-5.w-5.mr-2').count(), 1);
    assert.equal(await page.locator('form button').count(), 1);
    assert.equal(await page.locator('dialog').count(), 0);
    await page.locator('#code').fill('untouched');
    await size();
    const initial = calls.length;
    await page.evaluate(() => { for (let i = 0; i < 20; i++) document.querySelector('main').append(document.createElement('span')); });
    await frames();
    assert.equal(calls.length, initial, 'mutation scans do not poll offers or rewards');
    data.balance = '50.00';
    await open.click(); await cards.first().waitFor();
    assert.equal(await cards.count(), 4);
    assert.match(await dialog.textContent(), /当前可用余额：\$50\.00/);
    assert.match(await cards.first().textContent(), /日上限 \$3 · 月上限 \$60/);
    assert.match(await cards.first().textContent(), /未订阅/);
    assert.equal(await cards.locator('img').count(), 0, 'plain-text descriptions only');
    assert.match(await cards.nth(1).textContent(), /生效中，到期 2030-02-08 · 兑换将重置/);
    assert.match(await cards.nth(2).textContent(), /已暂停/); assert(await cards.nth(2).isDisabled());
    assert.match(await cards.nth(3).textContent(), /已过期，兑换将重开.*余额不足/); assert(await cards.nth(3).isDisabled());
    await cards.first().click(); await confirm.waitFor();
    assert.deepEqual(reads(exchange + 'quote').at(-1).body, { offer_id: 'month' });
    assert.match(await dialog.textContent(), /标准订阅组 · 30 天.*-\$20\.50.*\$50\.00 → \$29\.50/);
    assert.equal(await consent.count(), 0); assert(await confirm.isEnabled());
    await confirm.evaluate(node => { node.click(); node.click(); }); await refresh.waitFor();
    assert.equal(reads(exchange + 'redeem').length, 1);
    assert.deepEqual(reads(exchange + 'redeem')[0].body, { quote_token: [...quotes.keys()].at(-1), confirm_reset: false });
    assert.match(await dialog.textContent(), /兑换成功.*标准订阅组 · 30 天.*2030-03-03.*\$29\.50/);
    assert.equal(await page.locator('#code').inputValue(), 'untouched');
    await afterRequest(exchange + 'offers', () => refresh.click()); await open.waitFor();
    assert.equal(await page.locator('#code').inputValue(), '', 'successful exchange reloads the official page');
    await page.setViewportSize({ width: 390, height: 780 });
    await page.evaluate(() => document.documentElement.classList.add('dark')); await frames(); await size();
    await open.click(); await cards.first().waitFor(); await fits(dialog);
    await cards.nth(1).click(); await consent.waitFor(); await fits(dialog);
    assert.match(await dialog.locator('.helper-subex-warn').textContent(), /2030-02-08.*立即撤销.*剩余天数.*日、周、月.*清零.*30 天/);
    assert(!await consent.isChecked()); assert(await confirm.isDisabled());
    await consent.check(); assert(await confirm.isEnabled());
    await consent.uncheck(); assert(await confirm.isDisabled());
    const retry = dialog.getByRole('button', { name: '重新获取报价' });
    for (const [status, text] of [[409, '您的订阅状态已变化'], [410, '报价已过期']]) {
      redeemError = status;
      await consent.check(); await confirm.click(); await retry.waitFor();
      assert.ok((await dialog.getByRole('alert').textContent()).includes(text));
      const old = reads(exchange + 'redeem').at(-1).body.quote_token;
      await retry.click(); await consent.waitFor();
      assert.notEqual(old, [...quotes.keys()].at(-1));
      assert(!await consent.isChecked()); assert(await confirm.isDisabled(), 'a new quote needs new consent');
    }
    redeemError = 0;
    await consent.check(); await confirm.click(); await refresh.waitFor(); await fits(dialog);
    assert.deepEqual(reads(exchange + 'redeem').at(-1).body, { quote_token: [...quotes.keys()].at(-1), confirm_reset: true });
    assert.match(await dialog.textContent(), /原订阅已重置/);
    await close.click(); await navigate('/dashboard'); await frames();
    assert.equal(await wrapper.count(), 0);
    await navigate('/redeem/'); await open.waitFor();
    await open.click(); await cards.first().click(); await confirm.waitFor();
    await identity(''); await frames();
    assert.equal(await dialog.count(), 0); assert.equal(await wrapper.count(), 0);
    await page.evaluate(() => { document.documentElement.removeAttribute('lang'); localStorage.setItem('locale', 'en'); });
    await identity('another-member'); await open.waitFor();
    assert.equal(reads(exchange + 'offers').at(-1).locale, 'en');
    offersError = 404;
    await afterRequest(exchange + 'offers', () => open.click());
    assert.equal(await wrapper.count(), 0); assert.equal(await dialog.count(), 0, 'disabled while mounted');
    assert.ok(calls.filter(c => c.path.startsWith(exchange) && c.authorization === 'Bearer first-member').every(c => c.locale === 'zh-CN'));
    assert.ok(reads(exchange + 'offers').every(c => c.method === 'GET'));
    assert.ok([...reads(exchange + 'quote'), ...reads(exchange + 'redeem')].every(c => c.method === 'POST'));

    // Exercise the standalone monthly fallback, including a no-spam tab lifecycle.
    await navigate('/dashboard'); await identity(''); await frames();
    const rank = { month: '2030-01', award_id: 'rank-1', award_type: 'rank', rank: 1, amount: '30.00', tokens: 1e9,
      actual_cost: '123.45', claim_expires_at: '2030-02-08T00:00:00Z' };
    claims = [rank];
    const reward = page.locator('dialog.helper-native-claim-dialog');
    const claim = reward.locator('.helper-claim-primary');
    const later = reward.getByRole('button', { name: '稍后再领' });
    await identity('winner'); await reward.waitFor(); await fits(reward);
    assert.match(await reward.locator('time').textContent(), /7 天内领取 · 剩余 6 天/);
    const checked = reads(pending).length;
    await later.click(); await reward.waitFor({ state: 'detached' });
    const resume = async elapsed => {
      await page.evaluate(() => {
        Object.defineProperty(document, 'hidden', { value: true, configurable: true });
        document.dispatchEvent(new Event('visibilitychange'));
      });
      await page.clock.fastForward(elapsed);
      await page.evaluate(() => { delete document.hidden; document.dispatchEvent(new Event('visibilitychange')); });
      await frames();
    };
    await resume(60000); assert.equal(reads(pending).length, checked);
    await afterRequest(pending, () => resume(300000));
    assert.equal(await reward.count(), 0, 'later is remembered for this user and month');
    await afterRequest(pending, () => page.reload());
    assert.equal(await reward.count(), 0, 'later persists across reload within this tab');
    await identity('other-winner'); await reward.waitFor();
    assert.equal(await reward.getByRole('radio').count(), 0);
    await claim.evaluate(node => { node.click(); node.click(); }); await reward.locator('.helper-claim-burst').waitFor({ state: 'attached' });
    assert.match(await reward.textContent(), /\+\$30\.00.*已存入/);
    const posts = () => reads(native + 'rewards/claim');
    assert.equal(posts().length, 1); assert.deepEqual(posts()[0].body, { month: '2030-01', award_id: 'rank-1' });
    await reward.getByRole('button', { name: '开心收下' }).click();
    const dual = { ...rank, dual_honor: true, choice_group: 'joint' };
    claims = [dual, { ...dual, award_type: 'economical', rank: null, amount: '10.00', award_id: 'economical', unit_price: '0.12345' }];
    await identity('dual-winner');
    const choices = reward.getByRole('radio'); await choices.first().waitFor(); await fits(reward);
    assert.equal(await choices.count(), 2); assert(await choices.first().isChecked());
    await choices.last().check(); assert(!await choices.first().isChecked());
    await claim.click(); await reward.locator('.helper-claim-burst').waitFor({ state: 'attached' });
    assert.match(await reward.textContent(), /\+\$10\.00.*另一项奖励已自动放弃/);
    assert.deepEqual(posts().at(-1).body, { month: '2030-01', award_id: 'economical' });
    claims = [{ ...rank, claim_expires_at: await page.evaluate(() => new Date(Date.now() + 5000).toISOString()) }];
    await identity('short-window'); await later.waitFor();
    await page.clock.fastForward(6000);
    assert(await claim.isDisabled()); assert.match(await reward.textContent(), /领取期限已过/);
    await identity(''); await frames(); assert.equal(await reward.count(), 0, 'logout clears the overlay');
    claims = [rank];
    await page.evaluate(() => document.body.append(Object.assign(document.createElement('div'), { className: 'modal-overlay' })));
    await afterRequest(pending, () => identity('waiting-winner'));
    assert.equal(await reward.count(), 0, 'never cover another modal');
    await navigate('/custom/sub2api-helper-ranking'); await frames();
    await page.evaluate(() => document.querySelector('.modal-overlay').remove()); await frames();
    assert.equal(await reward.count(), 0, 'the ranking frame handles its own claims');
    claims = [];
    await afterRequest(pending, () => navigate('/dashboard'));
    assert.equal(await reward.count(), 0, 'a reward already claimed in the frame is not offered again');
    assert.ok(calls.every(c => c.ui === '1' && c.authorization?.startsWith('Bearer ')));
    assert.deepEqual(errors, []);
    console.log('Native subscription exchange and monthly reward regression passed');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
