/* Shared with the console. The catalog loads Chart.js only for an on-screen trend. */
window.helperLatencyTrend = (() => {
  const seconds = ms => ms == null ? '—' : ms < 100 ? `${ms}ms` : `${(ms / 1000).toFixed(ms < 10000 ? 2 : 1)}s`;
  const valueFormat = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 3 });
  const cursor = {
    id: 'hourCursor',
    afterDatasetsDraw(chart) {
      const point = chart.tooltip.getActiveElements()[0]?.element;
      if (!point) return;
      const { ctx, chartArea: { top, bottom } } = chart;
      ctx.save();
      ctx.strokeStyle = chart.scales.x.options.ticks.color;
      ctx.globalAlpha = 0.5;
      ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(point.x, top); ctx.lineTo(point.x, bottom); ctx.stroke();
      ctx.restore();
    }
  };

  // Mirrors sub2api's TokenUsageTrend.vue. Both series measure seconds, so share one axis.
  function trend(canvas, date, hours, key, external) {
    const dark = document.documentElement.classList.contains('dark');
    const text = dark ? '#e5e7eb' : '#374151', grid = dark ? '#374151' : '#e5e7eb';
    const median = dark && external ? '#06aecb' : '#06b6d4';
    const series = field => hours.map(h => h[key][field] == null ? null : h[key][field] / 1000);
    const config = {
      type: 'line',
      data: {
        labels: hours.map(h => `${date} ${h.label}`),
        datasets: [
          { label: '中位数', data: series('p50'), borderColor: median, backgroundColor: `${median}20`, fill: true, tension: 0.3 },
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
    if (external) {
      // The inline plots share a legend. Keep isolated observations visible without a row of touching dots.
      const { options } = config;
      config.plugins = [cursor];
      options.animation = false;
      options.layout = { padding: 5 };
      options.plugins.legend.display = false;
      options.plugins.tooltip.enabled = false;
      options.plugins.tooltip.external = external;
      delete options.plugins.tooltip.callbacks.footer;
      options.scales.x.display = options.scales.y.display = false;
      options.scales.y.beginAtZero = true;
      for (const dataset of config.data.datasets) {
        dataset.borderWidth = 2;
        dataset.pointRadius = dataset.data.map((_, i, values) => values[i - 1] == null && values[i + 1] == null ? 4 : 0);
        dataset.pointBackgroundColor = dataset.borderColor;
      }
    }
    const chart = new Chart(canvas, config);
    // The compact plot has no animations. Redraw its cursor without replaying the last pointer event.
    const redraw = () => external ? chart.draw() : chart.update('none');
    function clear() {
      if (!chart.canvas) return; // removing a focused canvas blurs it after destroy()
      chart.tooltip.setActiveElements([], { x: 0, y: 0 });
      redraw();
    }
    canvas.onkeydown = event => {
      if (event.key === 'Escape') return clear();
      const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
      if (!step) return;
      event.preventDefault();
      const current = chart.tooltip.getActiveElements()[0]?.index ?? (step < 0 ? hours.length : -1);
      for (let i = current + step; hours[i]; i += step) {
        if (hours[i][key].p50 == null) continue;
        const points = chart.getSortedVisibleDatasetMetas().map(meta => ({ datasetIndex: meta.index, index: i }));
        chart.tooltip.setActiveElements(points, { x: chart.scales.x.getPixelForValue(i), y: 0 });
        redraw();
        break;
      }
    };
    canvas.onblur = clear;
    return chart;
  }
  return { trend, seconds };
})();
