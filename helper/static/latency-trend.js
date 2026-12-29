/* Shared with the console. The catalog loads Chart.js only for an on-screen trend. */
window.helperLatencyTrend = (() => {
  const seconds = ms => ms == null ? '—' : ms < 100 ? `${ms}ms` : `${(ms / 1000).toFixed(ms < 10000 ? 2 : 1)}s`;
  const valueFormat = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 3 });
  // One text-high bar per hour in the catalog. Only the median controls the
  // scale: a single large P95 should not flatten the whole strip.
  function inlineBars(labels, median, p95, dark, external) {
    // Canvas cannot resolve var() itself. Use upstream teal if the theme sheet has not loaded.
    const style = getComputedStyle(document.documentElement);
    const accent = (step, fallback) => `rgb(${style.getPropertyValue(`--helper-primary-${step}`).trim() || fallback})`;
    const [past, recent, hover] = dark
      ? [accent(500, '20 184 166'), accent(300, '94 234 212'), accent(100, '204 251 241')]
      : [accent(600, '13 148 136'), accent(800, '17 94 89'), accent(950, '4 47 46')];
    return {
      type: 'bar',
      data: { labels, datasets: [{
        label: '中位数', data: median,
        backgroundColor: median.map((_, i) => i < median.length / 2 ? past : recent),
        hoverBackgroundColor: hover,
        categoryPercentage: 1, barPercentage: .7, maxBarThickness: 5,
        borderRadius: 1.5, minBarLength: 2
      }] },
      options: {
        responsive: true, maintainAspectRatio: false, animation: false,
        // The padded plot owns pointer events, including the space above short bars.
        // Do not replay synthetic clicks after a touch or snap gaps to a neighbouring bar.
        events: [],
        scales: {
          x: { display: false },
          y: { display: false, min: 0, max: Math.max(...median) || 1 }
        },
        plugins: {
          legend: { display: false },
          tooltip: {
            enabled: false, external,
            filter: item => item.raw != null,
            callbacks: { label: ({ raw, dataIndex }) => [
              `中位数: ${valueFormat.format(raw)}s`,
              `P95: ${p95[dataIndex] == null ? '—' : `${valueFormat.format(p95[dataIndex])}s`}`
            ] }
          }
        }
      }
    };
  }

  // The console mirrors sub2api's TokenUsageTrend.vue. Both series measure seconds, so share one axis.
  function trend(canvas, date, hours, key, external, control = canvas) {
    const dark = document.documentElement.classList.contains('dark');
    const text = dark ? '#e5e7eb' : '#374151', grid = dark ? '#374151' : '#e5e7eb';
    const metric = key === 'first_token' ? '首字延迟' : '总耗时';
    const labels = hours.map(h => `${date} ${h.label}${external ? ` · ${metric}` : ''}`);
    const series = field => hours.map(h => h[key][field] == null ? null : h[key][field] / 1000);
    const config = external ? inlineBars(labels, series('p50'), series('p95'), dark, external) : {
      type: 'line',
      data: {
        labels,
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
    };
    const chart = new Chart(canvas, config);
    function highlight(points, x) {
      if (!chart.canvas) return; // removing a focused canvas blurs it after destroy()
      if (external) chart.setActiveElements(points);
      chart.tooltip.setActiveElements(points, { x, y: 0 });
      if (external) chart.draw(); else chart.update('none');
    }
    const clear = () => highlight([], 0);
    function show(index) {
      if (hours[index]?.[key].p50 == null) return clear();
      const points = chart.getSortedVisibleDatasetMetas().map(meta => ({ datasetIndex: meta.index, index }));
      highlight(points, chart.scales.x.getPixelForValue(index));
    }
    function move(current, step) {
      for (let i = current + step; hours[i]; i += step) {
        if (hours[i][key].p50 != null) return show(i);
      }
    }
    if (external) {
      control.onfocus = () => { if (control.matches(':focus-visible')) move(hours.length, -1); };
      control.onpointerdown = control.onpointermove = event => {
        const x = event.clientX - canvas.getBoundingClientRect().left;
        const index = chart.scales.x.getValueForPixel(x);
        if (index !== chart.tooltip.getActiveElements()[0]?.index) show(index);
      };
      control.onpointerleave = event => { if (event.pointerType !== 'touch') clear(); };
      control.onpointercancel = clear;
      // A keyboard user can tab into the placeholder before the lazy scripts arrive.
      if (document.activeElement === control) control.onfocus();
    }
    control.onkeydown = event => {
      if (event.key === 'Escape') return clear();
      const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
      if (!step) return;
      event.preventDefault();
      const current = chart.tooltip.getActiveElements()[0]?.index ?? (step < 0 ? hours.length : -1);
      move(current, step);
    };
    control.onblur = clear;
    return chart;
  }
  return { trend, seconds };
})();
