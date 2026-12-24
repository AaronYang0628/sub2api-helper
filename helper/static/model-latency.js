/* 「运行与系统 → 今日模型性能」: per-model latency for today, with an hourly trend. */
window.helperModelLatency = (() => {
  const METRICS = { first_token: '首字延迟', duration: '总耗时' };
  // Survive page re-renders so an action elsewhere on the page keeps the chart open.
  let selected = '', metric = 'first_token';

  const seconds = ms => ms == null ? '—' : ms < 100 ? `${ms}ms` : `${(ms / 1000).toFixed(ms < 10000 ? 2 : 1)}s`;

  // Mirrors sub2api's TokenUsageTrend.vue. Both series measure seconds, so share one axis.
  function trend(canvas, date, hours, key) {
    const dark = document.documentElement.classList.contains('dark');
    const text = dark ? '#e5e7eb' : '#374151', grid = dark ? '#374151' : '#e5e7eb';
    const series = field => hours.map(h => h[key][field] == null ? null : h[key][field] / 1000);
    const valueFormat = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 3 });
    const chart = new Chart(canvas, {
      type: 'line',
      data: {
        labels: hours.map(h => `${date} ${h.label}`),
        datasets: [
          { label: '中位数', data: series('p50'), borderColor: '#06b6d4', backgroundColor: '#06b6d420', fill: true, tension: 0.3 },
          { label: 'P95', data: series('p95'), borderColor: '#8b5cf6', backgroundColor: '#8b5cf620', borderDash: [5, 5], fill: false, tension: 0.3 }
        ]
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: { intersect: false, mode: 'index' },
        plugins: {
          legend: {
            position: 'top',
            labels: { color: text, usePointStyle: true, pointStyle: 'circle', padding: 15, font: { size: 11 } }
          },
          tooltip: {
            callbacks: {
              label: context => `${context.dataset.label}: ${valueFormat.format(context.raw)}s`,
              footer: items => {
                const hour = hours[items[0]?.dataIndex];
                return hour ? `请求数: ${hour.requests} | 有效样本: ${hour[key].count}` : '';
              }
            }
          }
        },
        scales: {
          x: { grid: { color: grid }, ticks: { color: text, font: { size: 10 } } },
          y: { grid: { color: grid }, ticks: { color: text, font: { size: 10 }, callback: value => `${value}s` } }
        }
      }
    });
    // Arrow keys show the same native tooltip as a pointer, skipping gaps.
    canvas.onkeydown = event => {
      const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
      if (!step) return;
      event.preventDefault();
      const current = chart.tooltip.getActiveElements()[0]?.index ?? (step < 0 ? hours.length : -1);
      for (let i = current + step; hours[i]; i += step) {
        if (!hours[i][key].count) continue;
        const points = chart.getSortedVisibleDatasetMetas().map(meta => ({ datasetIndex: meta.index, index: i }));
        chart.tooltip.setActiveElements(points, { x: chart.scales.x.getPixelForValue(i), y: 0 });
        chart.update('none');
        break;
      }
    };
    canvas.onblur = () => {
      if (!chart.canvas) return; // removing a focused canvas blurs it after destroy()
      chart.tooltip.setActiveElements([], { x: 0, y: 0 });
      chart.update('none');
    };
    return chart;
  }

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
    // alive() is asked first: it also handles a session that expired while waiting.
    const current = () => alive() && section.isConnected;
    const body = el('div', { class: 'card-body model-latency' }, el('p', { class: 'muted', role: 'status' }, '正在读取今日使用记录…'));
    let chart;
    function paint(data, focus) {
      const model = data.models.find(m => m.model === selected) || data.models[0];
      selected = model.model;
      // Rebuilding keeps where the table was scrolled and whether the hourly rows were open.
      const list = () => body.querySelector('.ml-models .table-wrap');
      const { scrollTop = 0, scrollLeft = 0 } = list() || {};
      const open = body.querySelector('details')?.open;
      chart?.destroy();
      body.replaceChildren(...report(data, model, next => paint(data, next)));
      const canvas = body.querySelector('canvas');
      chart = canvas && trend(canvas, data.date, model.hours, metric);
      Object.assign(list(), { scrollTop, scrollLeft });
      if (open) body.querySelector('details').open = true;
      if (focus) body.querySelector(focus)?.focus({ preventScroll: true });
    }
    async function load() {
      try {
        for (;;) {
          const data = await request('/model-latency');
          if (!current()) return;
          if (data.complete) {
            if (!data.models.length) return body.replaceChildren(el('p', { class: 'muted' }, '今天还没有使用记录。'));
            paint(data);
            // The console replaces the main element's children on navigation or logout.
            const observer = new MutationObserver(() => {
              if (!section.isConnected) {
                observer.disconnect();
                chart?.destroy();
              } else if (chart) paint(data);
            });
            observer.observe(section.parentNode, { childList: true });
            observer.observe(document.documentElement, { attributes: true, attributeFilter: ['class'] });
            return;
          }
          body.replaceChildren(el('p', { class: 'muted', role: 'status' }, `今日记录较多，正在分批读取：${data.read} / ${data.total}`));
        }
      } catch (error) {
        if (!current()) return;
        body.replaceChildren(notice(`模型性能读取失败：${errorText(error)}`, 'error'));
      }
    }
    const section = el('section', { id: 'system-latency', class: 'rules-section' }, card('今日模型性能', '各模型的首字延迟和总耗时，点击模型查看今天的变化', body));
    // Read only once the panel is on screen: a page left before it rendered must not cost a day's read.
    new ResizeObserver((_, observer) => {
      if (!section.isConnected) return;
      observer.disconnect();
      load();
    }).observe(section);
    return section;
  }

  return { panel };
})();
