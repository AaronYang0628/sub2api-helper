/* Shared with the console. The catalog loads Chart.js only for an on-screen trend. */
window.helperLatencyTrend = (() => {
  const seconds = ms => ms == null ? '—' : ms < 100 ? `${ms}ms` : `${(ms / 1000).toFixed(ms < 10000 ? 2 : 1)}s`;
  const valueFormat = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 3 });
  // One text-high bar per hour in the catalog. Only the median controls the
  // scale: a single large P95 should not flatten the whole strip.
  function inlineBars(labels, median, p95, dark, external) {
    const [past, recent] = dark ? ['#757c8b', '#aeb4c0'] : ['#afb2bb', '#898d99'];
    return {
      type: 'bar',
      data: { labels, datasets: [{
        label: '中位数', data: median,
        backgroundColor: median.map((_, i) => i < median.length / 2 ? past : recent),
        hoverBackgroundColor: dark ? '#e2e8f0' : '#475569',
        categoryPercentage: 1, barPercentage: .7, maxBarThickness: 5,
        borderRadius: 1.5, minBarLength: 2
      }] },
      options: {
        responsive: true, maintainAspectRatio: false, animation: false,
        interaction: { intersect: false, mode: 'index', axis: 'x' },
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
    const labels = hours.map(h => `${date} ${h.label}`);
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
    control.onkeydown = event => {
      if (event.key === 'Escape') return clear();
      const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
      if (!step) return;
      event.preventDefault();
      const current = chart.tooltip.getActiveElements()[0]?.index ?? (step < 0 ? hours.length : -1);
      for (let i = current + step; hours[i]; i += step) {
        if (hours[i][key].p50 == null) continue;
        const points = chart.getSortedVisibleDatasetMetas().map(meta => ({ datasetIndex: meta.index, index: i }));
        highlight(points, chart.scales.x.getPixelForValue(i));
        break;
      }
    };
    control.onblur = clear;
    return chart;
  }
  return { trend, seconds };
})();
