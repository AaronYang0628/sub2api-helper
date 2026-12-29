/* 「运行与系统 · 今日模型性能」: per-model latency for today, with an hourly trend. */
window.helperModelLatency = (() => {
  const METRICS = { first_token: '首字延迟', duration: '总耗时' };
  // Survive page re-renders so an action elsewhere on the page keeps the chart open.
  let selected = '', metric = 'first_token';

  const { trend, seconds } = window.helperLatencyTrend || {};

  function detail(model, redraw) {
    const toggle = el('div', { class: 'ml-toggle', role: 'group', 'aria-label': '图表指标' },
      Object.entries(METRICS).map(([key, label]) => el('button', {
        type: 'button', 'aria-pressed': String(metric === key), 'data-metric': key,
        onclick: () => { metric = key; redraw(`[data-metric="${key}"]`); }
      }, label)));
    const title = `${model.model} · ${METRICS[metric]}`;
    return el('div', { class: 'ml-detail' },
      el('div', { class: 'card p-4' },
        el('div', { class: 'ml-head' }, el('h3', { class: 'mb-4 text-sm font-semibold text-gray-900 dark:text-white' }, title), toggle),
        model.hours.some(h => h[metric].count)
          ? el('div', { class: 'h-48' }, el('canvas', { tabindex: '0', role: 'img', 'aria-label': `${title}，左右方向键查看各小时数值` }))
          : el('p', { class: 'ml-none flex h-48 items-center justify-center text-sm text-gray-500 dark:text-gray-400' },
            metric === 'first_token' ? '这个模型今天没有记录到首字时间（通常只有流式请求会记录）。' : '今天没有记录到耗时。')),
      el('details', {}, el('summary', {}, '逐小时数据'), table(['时间', '请求数', '有效样本', `${METRICS[metric]}中位数`, `${METRICS[metric]} P95`],
        model.hours.filter(h => h.requests).map(h => row([h.label, h.requests, h[metric].count, seconds(h[metric].p50), seconds(h[metric].p95)])))));
  }

  function report(data, model, redraw) {
    const rows = data.models.map(model => el('tr', { class: model.model === selected ? 'ml-selected' : '', onclick: () => { selected = model.model; redraw('.ml-selected button'); } },
      [el('button', { type: 'button', class: 'ml-model', 'aria-pressed': String(model.model === selected) }, model.model),
        model.requests, seconds(model.first_token.p50), seconds(model.first_token.p95), seconds(model.duration.p50), seconds(model.duration.p95),
        model.tokens_per_second == null ? '—' : `${model.tokens_per_second} tok/s`].map(cell => el('td', {}, cell))));
    return [
      el('div', { class: 'ml-models' }, table(['模型', '请求数', '首字中位数', '首字 P95', '耗时中位数', '耗时 P95', '输出速度'], rows)),
      detail(model, redraw),
      el('p', { class: 'caption' }, `${data.date} 00:00 起共 ${data.records} 条记录，更新于 ${data.updated_at.slice(11, 16)}（${data.timezone}）。`
        + '中位数表示一半请求比它快，P95 表示最慢的 5% 从这里开始。首字延迟只统计记录了首字时间的请求。数据来自原站使用记录，没有写入记录的请求不在内；按记录时间归入小时。'
        + (data.hidden_models ? `另有 ${data.hidden_models} 个请求较少的模型未列出。` : ''))
    ];
  }

  function panel(request, alive) {
    let chart, paintedDark, detachObserver, themeObserver;
    let started = false;
    const isDark = () => document.documentElement.classList.contains('dark');
    const body = el('div', { class: 'card-body model-latency' }, button('查看今日性能', () => load(), 'primary'));
    const section = el('section', { id: 'system-latency', class: 'rules-section' },
      card('今日模型性能', '各模型的首字延迟和总耗时，点击模型查看今天的变化', body));
    // alive() is asked first: it also handles a session that expired while waiting.
    const current = () => alive() && section.isConnected;
    function cleanup() {
      detachObserver?.disconnect(); detachObserver = null;
      themeObserver?.disconnect(); themeObserver = null;
      chart?.destroy(); chart = null;
    }
    function paint(data, focus) {
      const model = data.models.find(m => m.model === selected) || data.models[0];
      selected = model.model;
      // Rebuilding keeps where the table was scrolled and whether the hourly rows were open.
      const list = () => body.querySelector('.ml-models .table-wrap');
      const { scrollTop = 0, scrollLeft = 0 } = list() || {};
      const open = body.querySelector('details')?.open;
      chart?.destroy();
      chart = null;
      body.replaceChildren(...report(data, model, next => paint(data, next)));
      const canvas = body.querySelector('canvas');
      chart = canvas && trend(canvas, data.date, model.hours, metric);
      paintedDark = isDark();
      Object.assign(list(), { scrollTop, scrollLeft });
      if (open) body.querySelector('details').open = true;
      if (focus) body.querySelector(focus)?.focus({ preventScroll: true });
    }
    function watch(data) {
      detachObserver?.disconnect();
      themeObserver?.disconnect();
      // Observe main (or body) with subtree so removing an ancestor wrapper still destroys the chart.
      const root = section.closest('main') || document.body;
      detachObserver = new MutationObserver(() => {
        if (!section.isConnected) cleanup();
      });
      detachObserver.observe(root, { childList: true, subtree: true });
      themeObserver = new MutationObserver(() => {
        if (!section.isConnected) cleanup();
        else if (chart && isDark() !== paintedDark) paint(data);
      });
      themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ['class'] });
    }
    async function load() {
      if (started || !current()) return;
      started = true;
      if (!trend || !window.Chart) {
        body.replaceChildren(notice('模型性能图表资源加载失败，请刷新页面后重试。', 'error'));
        return;
      }
      body.replaceChildren(el('p', { class: 'muted', role: 'status' }, '正在读取今日使用记录…'));
      try {
        for (;;) {
          const data = await request('/model-latency');
          if (!current()) return;
          if (data.complete) {
            if (!data.models.length) return body.replaceChildren(el('p', { class: 'muted' }, '今天还没有使用记录。'));
            paint(data);
            watch(data);
            return;
          }
          body.replaceChildren(el('p', { class: 'muted', role: 'status' }, `今日记录较多，正在分批读取：${data.read} / ${data.total}`));
        }
      } catch (error) {
        if (!current()) return;
        body.replaceChildren(notice(`模型性能读取失败：${errorText(error)}`, 'error'));
      }
    }
    section.load = load;
    return section;
  }

  return { panel };
})();
