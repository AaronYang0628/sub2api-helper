/* Offline regression for 「运行与系统 · 今日模型性能」: real console, mocked read-only API. */
'use strict';
const assert = require('node:assert/strict');
const path = require('node:path');
const { createRequire } = require('node:module');
const root = path.resolve(__dirname, '../..');
const { chromium } = createRequire(path.join(root, 'ui/package.json'))(process.env.HELPER_PLAYWRIGHT_PATH || 'playwright-core');
const origin = 'https://console.example.invalid';
const admin = '/_helper/api/admin';
const shots = process.env.HELPER_SCREENSHOT_DIR;

const spread = (p50, p95, count) => ({ count, p50, p95 });
const clockText = h => `${String(h).padStart(2, '0')}:00`;
const hour = (h, first, duration, requests = 0) => ({
  label: clockText(h), until: clockText(h + 1), requests, tokens_per_second: requests ? 42.5 : null,
  first_token: first ? spread(first[0], first[1], requests) : spread(null, null, 0),
  duration: duration ? spread(duration[0], duration[1], requests) : spread(null, null, 0),
});
// Real zero at midnight, partial first-token coverage at 09:00, no requests at 10:00.
const day = [
  [0, 1100], [420, 1500], [630, 2500], [520, 1800], [600, 2100], [230, 1200], [420, 1300], [480, 1450],
  [900, 1700], [1000, 2100], null, [2400, 5600], [3000, 7200], [2600, 6500], [2100, 4100], [1500, 3700],
  [1750, 3900], [1900, 4400], [2200, 4700], [1300, 3100], [1340, 2800], [1400, 2600], [800, 2000], [630, 1700]
].map((values, h) => values ? hour(h, values, [values[0] + 7000, values[1] + 16900], 20) : hour(h));
day[9].first_token.count = 14;
const model = (name, requests, hours, first = [1800, 5200]) => ({
  model: name, requests, tokens_per_second: 42.5, hours,
  first_token: first ? spread(...first, requests) : spread(null, null, 0), duration: spread(9000, 31000, requests),
});
const report = {
  complete: true, date: '2026-12-23', timezone: 'Asia/Shanghai', updated_at: '2026-12-23T23:30:05+08:00', records: 530,
  models: [
    model('deepseek-v4-pro', 460, day),
    model('glm-5-batch', 70, day.map((_, h) => h === 9 ? hour(h, null, [4000, 9000], 70) : hour(h)), null),
  ],
};

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.HELPER_CHROMIUM_PATH || '/usr/bin/chromium',
    headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] });
  try {
    const page = await browser.newPage({ locale: 'zh-CN', timezoneId: 'Asia/Shanghai', viewport: { width: 1280, height: 900 }, serviceWorkers: 'block' });
    page.setDefaultTimeout(8000);
    await page.addInitScript(() => sessionStorage.setItem('helper_setup_session', 'fixture-only'));
    const errors = [];
    let replies = [], reads = 0, holdSchedules = null, holdStatus = null, holdLatency = null;
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', async route => {
      const request = route.request(), url = new URL(request.url()), key = url.pathname;
      if (url.origin !== origin || request.method() !== 'GET') {
        errors.push(`Unexpected ${request.method()} ${url.pathname}`);
        return route.abort();
      }
      if (key === '/_helper/setup' || /^\/_helper\/static\/[\w.-]+\.(js|css)$/.test(key)) {
        return route.fulfill({ path: path.join(root, 'helper/static', key === '/_helper/setup' ? 'index.html' : path.basename(key)) });
      }
      if (key === `${admin}/connection`) return route.fulfill({ json: { configured: true, upstream_url: origin } });
      if (key === `${admin}/status`) {
        if (holdStatus) { const wait = holdStatus; holdStatus = null; await wait; }
        return route.fulfill({ json: { timezone: 'Asia/Shanghai', upstream_url: origin, engine: { running: true } } });
      }
      if (key === `${admin}/accounts`) return route.fulfill({ json: [{ id: 1, name: 'acc-1', schedulable: true }] });
      if (key === `${admin}/schedules`) {
        if (holdSchedules) await holdSchedules;
        return route.fulfill({ json: [] });
      }
      if (key === `${admin}/rules` || key === `${admin}/automations`) return route.fulfill({ json: [] });
      if (key === `${admin}/audit`) return route.fulfill({ json: { items: [], total: 0, page: 1, page_size: 20, max_id: null } });
      if (key === `${admin}/compatibility`) {
        return route.fulfill({ json: { upstream_commit: 'abc1234', latest_commit: 'abc1234', update_available: false, update_skipped: false, skip_automatic: false, checked_at: '2026-12-23T23:00:00Z', checks: [] } });
      }
      if (key === `${admin}/modules`) return route.fulfill({ json: {} });
      if (key === `${admin}/menu-settings`) return route.fulfill({ json: { public_origin: origin, ready: true, in_sync: true, problems: [] } });
      if (key === `${admin}/model-latency`) {
        reads += 1;
        if (holdLatency) await holdLatency;
        return route.fulfill(replies.length > 1 ? replies.shift() : replies[0]);
      }
      // Unrelated tab endpoints report their own failures and must not block this page.
      return route.fulfill({ status: 503, json: { detail: '此测试未提供' } });
    });

    const panel = page.locator('#system-latency');
    const loadButton = panel.getByRole('button', { name: '查看今日性能', exact: true });
    replies = [{ json: { complete: false, read: 1000, total: 1900 } }, { json: report }];
    await page.goto(`${origin}/_helper/setup#system`);
    await page.locator('.detail-grid').waitFor();
    await panel.waitFor();
    await page.locator('#system-compatibility').waitFor();
    await page.locator('#system-audit').waitFor();
    await page.locator('#system-fallback').waitFor();
    assert.equal(await page.locator('.helper-subnav, .helper-subtab').count(), 0, 'system page renders flat without secondary tabs');
    assert.equal(await panel.locator('h2').textContent(), '今日模型性能');
    await loadButton.waitFor();
    await page.waitForTimeout(100);
    assert.equal(reads, 0, '#system shows the complete performance card without starting a usage scan');

    // Deep-linking to #audit must also render the flat page without scanning latency.
    await page.goto(`${origin}/_helper/setup#audit`);
    await page.reload();
    await page.locator('#system-audit').waitFor();
    await loadButton.waitFor();
    await page.waitForTimeout(100);
    assert.equal(reads, 0, '#audit never starts a usage scan');

    // Clicking the button hides it immediately; duplicate load calls while pending must be ignored.
    let releaseLatency;
    holdLatency = new Promise(resolve => { releaseLatency = resolve; });
    await Promise.all([page.waitForRequest(`${origin}${admin}/model-latency`), loadButton.click()]);
    assert.equal(await loadButton.count(), 0, 'button disappears as soon as loading starts');
    await panel.getByText('正在读取今日使用记录…').waitFor();
    await panel.evaluate(node => { node.load(); node.load(); });
    await page.evaluate(() => { location.hash = '#latency'; });
    await page.waitForTimeout(100);
    assert.equal(reads, 1, 'duplicate load calls and same-page #latency hashchange while pending do not double-read');
    releaseLatency();
    holdLatency = null;
    await panel.locator('.ml-models tbody tr').first().waitFor();
    assert.equal(replies.length, 1, 'a partial read is continued until complete');
    assert.equal(reads, 2, 'batched read issues exactly one follow-up request');
    assert.equal(await loadButton.count(), 0, 'button remains hidden after data loads');
    await panel.evaluate(node => node.load());
    await page.evaluate(() => { location.hash = '#system'; });
    await page.evaluate(() => { location.hash = '#latency'; });
    await page.waitForTimeout(100);
    assert.equal(reads, 2, 'section.load() stays idempotent after completion');
    assert.deepEqual(await panel.locator('.ml-model').allTextContents(), ['deepseek-v4-pro', 'glm-5-batch']);
    assert.equal(await panel.locator('.ml-detail h3').textContent(), 'deepseek-v4-pro · 首字延迟');
    const canvas = panel.locator('.ml-detail canvas');
    const inspect = () => canvas.evaluate(node => {
      const chart = Chart.getChart(node);
      const { legend } = chart.options.plugins;
      return {
        version: Chart.version, id: chart.id, height: chart.height, labels: chart.data.labels,
        datasets: chart.data.datasets.map(d => [d.label, d.data, d.borderColor, d.backgroundColor, d.fill, d.tension, d.borderDash || []]),
        segments: chart.getDatasetMeta(0).dataset.segments.map(s => [s.start, s.end]),
        legend: [legend.position, legend.align, legend.labels.usePointStyle, legend.labels.pointStyle,
          legend.labels.padding, legend.labels.font.size, legend.labels.color],
        interaction: [chart.options.interaction.mode, chart.options.interaction.intersect],
        axes: Object.values(chart.scales).map(s => [s.id, s.options.ticks.color, s.options.grid.color, s.options.ticks.font.size])
      };
    });
    const instances = () => page.evaluate(() => Object.values(Chart.instances).map(c => c.id));
    const capture = async name => {
      if (!shots) return;
      await page.mouse.move(0, 0);
      await page.waitForFunction(() => {
        const chart = Chart.getChart(document.querySelector('.ml-detail canvas'));
        return chart.getSortedVisibleDatasetMetas().every(meta => meta.data.every(point =>
          point.skip || point.y === point.getProps(['y'], true).y));
      });
      await panel.locator('.ml-detail .card').screenshot({ path: path.join(shots, `latency-${name}.png`), animations: 'disabled' });
    };
    const first = await inspect();
    assert.equal(first.version, '4.5.1');
    assert.equal(await canvas.evaluate(node => Chart.getChart(node).options.plugins.tooltip.enabled), true,
      'the console retains its native tooltip when sharing the catalog trend configuration');
    assert.equal(first.height, 192);
    assert.deepEqual(first.labels, day.map(h => `2026-12-23 ${h.label}`));
    const values = field => day.map(h => h.first_token.count ? h.first_token[field] / 1000 : null);
    assert.deepEqual(first.datasets, [
      ['中位数', values('p50'), '#06b6d4', '#06b6d420', true, 0.3, []],
      ['P95', values('p95'), '#8b5cf6', '#8b5cf620', false, 0.3, [5, 5]]
    ]);
    assert.deepEqual(first.segments, [[0, 9], [11, 23]], 'an empty hour is a gap, not a zero');
    assert.deepEqual(first.legend, ['top', 'center', true, 'circle', 15, 11, '#374151']);
    assert.deepEqual(first.interaction, ['index', false]);
    assert.deepEqual(first.axes, ['x', 'y'].map(axis => [axis, '#374151', '#e5e7eb', 10]));
    await capture('light');

    await canvas.focus();
    await page.keyboard.press('ArrowLeft');
    assert.deepEqual(await canvas.evaluate(node => Chart.getChart(node).tooltip.title), ['2026-12-23 23:00']);
    const point = await canvas.evaluate(node => {
      const { scales, chartArea } = Chart.getChart(node);
      return { x: scales.x.getPixelForValue(9), y: chartArea.top + 1 };
    });
    await canvas.hover({ position: point });
    await page.waitForFunction(() => Chart.getChart(document.querySelector('.ml-detail canvas')).tooltip.title[0] === '2026-12-23 09:00');
    assert.deepEqual(await canvas.evaluate(node => {
      const { body, footer } = Chart.getChart(node).tooltip;
      return [...body.flatMap(item => item.lines), ...footer];
    }), ['中位数: 1.00s', 'P95: 2.10s', '请求数: 20 | 有效样本: 14']);

    await panel.getByRole('button', { name: '总耗时', exact: true }).click();
    assert.equal(await panel.locator('.ml-detail h3').textContent(), 'deepseek-v4-pro · 总耗时');
    const duration = await inspect();
    assert.notEqual(duration.id, first.id);
    assert.deepEqual(await instances(), [duration.id], 'switching metric destroys the old chart');
    assert.deepEqual(duration.datasets.map(d => d[1][9]), [8, 19]);
    await panel.getByText('逐小时数据').click();
    for (const name of ['首字延迟', '总耗时']) await panel.getByRole('button', { name, exact: true }).click();
    assert.equal(await panel.locator('details').evaluate(node => node.open), true, 'switching the metric keeps the hourly rows open');
    assert.match(await panel.locator('details tbody').textContent(), /09:0020208\.00s19\.0s/);

    await panel.getByRole('button', { name: 'glm-5-batch', exact: true }).click();
    assert.equal(await panel.locator('.ml-detail h3').textContent(), 'glm-5-batch · 总耗时');
    const batch = await inspect();
    assert.deepEqual(batch.datasets.map(d => d[1].filter(value => value != null)), [[4], [9]]);
    assert.deepEqual(await instances(), [batch.id], 'switching model destroys the old chart');
    await panel.getByRole('button', { name: '首字延迟', exact: true }).click();
    assert.match(await panel.locator('.ml-none').textContent(), /只有流式请求/);
    assert.equal(await canvas.count(), 0);
    assert.deepEqual(await instances(), []);

    await panel.getByRole('button', { name: 'deepseek-v4-pro', exact: true }).click();
    await canvas.focus();
    await page.keyboard.press('ArrowLeft'); // a repaint must cope with removing the focused chart
    await page.evaluate(() => document.documentElement.classList.add('dark'));
    const dark = await inspect();
    assert.deepEqual(dark.axes, ['x', 'y'].map(axis => [axis, '#e5e7eb', '#374151', 10]));
    assert.equal(dark.legend.at(-1), '#e5e7eb');
    assert.deepEqual(await instances(), [dark.id]);
    await capture('dark');
    await page.setViewportSize({ width: 390, height: 844 });
    await page.waitForFunction(() => {
      const node = document.querySelector('.ml-detail canvas');
      return Math.abs(Chart.getChart(node).width - node.parentNode.clientWidth) <= 1;
    });
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), '390px: the panel never widens the page');
    await capture('dark-phone');
    await page.evaluate(() => document.documentElement.classList.remove('dark'));
    await capture('light-phone');

    await page.setViewportSize({ width: 1280, height: 900 });
    // Direct #latency deep link auto-loads on cold load without clicking the button.
    replies = [{ json: report }];
    reads = 0;
    await page.goto(`${origin}/_helper/setup#latency`);
    await page.reload();
    await panel.locator('.ml-models tbody tr').first().waitFor();
    assert.equal(reads, 1, 'direct #latency link automatically loads performance data');
    assert.equal(await loadButton.count(), 0);

    // Explicit #latency reloads verify empty and error states.
    replies = [{ json: { ...report, records: 0, models: [] } }];
    await page.goto(`${origin}/_helper/setup#latency`);
    await page.reload();
    await panel.getByText('今天还没有使用记录。').waitFor();
    assert.equal(await loadButton.count(), 0);
    replies = [{ status: 502, json: { detail: 'sub2api 使用记录分页不完整，请重试' } }];
    await page.goto(`${origin}/_helper/setup#latency`);
    await page.reload();
    await panel.getByText('模型性能读取失败：sub2api 使用记录分页不完整，请重试').waitFor();
    assert.equal(await loadButton.count(), 0);

    // Same-page hashchange from #system to #latency triggers section.load() once.
    replies = [{ json: report }];
    reads = 0;
    await page.goto(`${origin}/_helper/setup#system`);
    await page.reload();
    await page.locator('.detail-grid').waitFor();
    await loadButton.waitFor();
    assert.equal(reads, 0);
    await page.evaluate(() => { location.hash = '#latency'; });
    await panel.locator('.ml-models tbody tr').first().waitFor();
    assert.equal(reads, 1, 'same-page hashchange to #latency triggers load');
    assert.equal(await loadButton.count(), 0);
    await page.evaluate(() => { location.hash = '#audit'; });
    await page.evaluate(() => { location.hash = '#latency'; });
    await page.waitForTimeout(100);
    assert.equal(reads, 1, 'repeating same-page #latency hashchange does not re-scan');

    // Leaving before a slow system or #latency page finishes rendering must not cost a day's read.
    let release;
    replies = [{ json: report }];
    await page.goto(`${origin}/_helper/setup#rules`);
    await page.reload();
    await page.locator('#navigation [href="#system"]').waitFor();
    reads = 0;
    holdSchedules = new Promise(resolve => { release = resolve; });
    await Promise.all([page.waitForRequest(`${origin}${admin}/schedules`), page.locator('#navigation [href="#system"]').click()]);
    await page.locator('#navigation [href="#accounts"], #navigation [href="#rules"]').first().click();
    release();
    await page.waitForTimeout(400);
    assert.equal(reads, 0, 'an abandoned system page reads no usage records');
    holdSchedules = null;
    holdStatus = new Promise(resolve => { release = resolve; });
    await Promise.all([page.waitForRequest(`${origin}${admin}/status`), page.evaluate(() => { location.hash = '#latency'; })]);
    await page.locator('#navigation [href="#rules"]').click();
    release();
    await page.waitForTimeout(400);
    assert.equal(reads, 0, 'an abandoned #latency page reads no usage records');

    await page.locator('#navigation [href="#system"]').click();
    await page.locator('.detail-grid').waitFor();
    await loadButton.waitFor();
    assert.equal(reads, 0);
    await loadButton.click();
    await panel.locator('.ml-models tbody tr').first().waitFor();
    assert.equal(reads, 1);
    assert.equal((await instances()).length, 1);
    await page.locator('#navigation [href="#rules"]').click();
    await panel.waitFor({ state: 'detached' });
    assert.deepEqual(await instances(), [], 'leaving the page destroys the last chart');

    // Removing a wrapper section around #system-latency must destroy the chart and clean up observers.
    await page.locator('#navigation [href="#system"]').click();
    await loadButton.waitFor();
    await panel.evaluate(node => {
      const wrapper = document.createElement('section');
      wrapper.dataset.testWrapper = '1';
      node.replaceWith(wrapper);
      wrapper.append(node);
    });
    await loadButton.click();
    await panel.locator('.ml-models tbody tr').first().waitFor();
    assert.equal((await instances()).length, 1);
    await page.evaluate(() => document.querySelector('[data-test-wrapper]')?.remove());
    await panel.waitFor({ state: 'detached' });
    assert.deepEqual(await instances(), [], 'removing a wrapper section destroys the chart');
    await page.evaluate(() => {
      document.documentElement.classList.add('dark');
      document.documentElement.classList.remove('dark');
    });
    assert.deepEqual(await instances(), [], 'detached theme observer does not recreate charts');

    // Missing chart renderer fails only when requested, without scanning or breaking sibling panels.
    const readsBeforeMissing = reads;
    await page.goto(`${origin}/_helper/setup#rules`);
    await page.route('**/latency-trend.js', route => route.abort(), { times: 1 });
    await page.reload();
    await page.locator('#navigation [href="#system"]').click();
    await page.locator('.detail-grid').waitFor();
    await loadButton.waitFor();
    assert.equal(reads, readsBeforeMissing, 'a missing renderer does not scan while unrequested');
    await loadButton.click();
    await panel.getByText(/图表资源加载失败/).waitFor();
    assert.equal(await loadButton.count(), 0);
    await page.locator('.detail-grid').waitFor();
    await page.locator('#system-audit').waitFor();
    await page.locator('#navigation [href="#modules"]').click();
    await page.locator('.module-grid').waitFor();
    assert.equal(reads, readsBeforeMissing, 'a missing renderer must not start a scan or break the system page');
    assert.deepEqual(errors, []);
    console.log('Model latency panel: on-demand button, #latency deep link and hashchange, batched read, gaps, tooltip, metric and model switching, narrow dark layout, empty and error states, abandoned page, wrapper unmount');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
