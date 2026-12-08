// Self-contained local preview of the production public view. No sessions, backend or network.
// node site/build-cashbook-preview.mjs [output.html]
import { readFile, writeFile, mkdir } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const out = path.resolve(process.argv[2] || path.join(root, '.tmp/cashbook-preview.html'));
const asset = name => readFile(path.join(root, 'helper/static', name), 'utf8');
const css = (await Promise.all(['style.css', 'operations-view.css'].map(asset))).join('\n');
// The scripts feature.html gives this view, in its order; the marks are payment-icons.js.
const view = (await Promise.all(['icons.js', 'payment-icons.js', 'subscription-platform.js', 'operations-view.js'].map(asset))).join('\n');
// Fictional transactions in minor currency units. Only public fields enter the page: a payment is a
// canonical mark id, never the wording an administrator saved for it, and nobody is named.
const entries = [
  ['2026-12-19', 'expense', 'subscription', 10400, 'openai', 'OpenAI', true, 'card'],
  ['2026-12-18', 'income', 'recharge', 6800, '', '', false, 'alipay'],
  ['2026-12-12', 'expense', 'electricity', 1500, '', '', false, ''],
  ['2026-12-07', 'expense', 'subscription', 2800, 'zhipu', '智谱 GLM', false, 'bank'],
  ['2026-12-03', 'income', 'recharge', 5500, '', '', false, 'wechat'],
  ['2026-11-23', 'expense', 'fees', 120, '', '', false, ''],
  ['2026-11-15', 'expense', 'servers', 7500, '', '', false, 'cash'],
  ['2026-11-01', 'income', 'recharge', 9200, '', '', false, ''],
];
function preview(data) {
  const amount = n => (n / 100).toFixed(2);
  const totals = rows => {
    const sum = side => rows.reduce((n, r) => n + (r[1] === side ? r[3] : 0), 0);
    return { income: amount(sum('income')), expense: amount(sum('expense')), net: amount(sum('income') - sum('expense')) };
  };
  const request = async query => {
    const period = query.get('period'), year = period.slice(0, 4), annual = data.filter(r => r[0].startsWith(year));
    const rows = annual.filter(r => r[0].startsWith(period));
    const categories = { income: [], expense: [] };
    for (const side of Object.keys(categories)) {
      const grouped = new Map();
      for (const [, direction, category, n] of rows) if (direction === side) grouped.set(category, (grouped.get(category) || 0) + n);
      categories[side] = [...grouped].map(([category, n]) => ({ category, amount: amount(n) }));
    }
    const page = Number(query.get('page')), page_size = Number(query.get('page_size'));
    return { period, timezone:'Asia/Shanghai', currency:'CNY', page, page_size, total: rows.length, categories,
      summary: totals(rows), annual_summary: {year: Number(year), count: annual.length, ...totals(annual)},
      items: rows.slice((page-1)*page_size, page*page_size).map(([date, direction, category, n, platform, label, planned, payment]) => {
        const method = PAYMENT_METHODS.find(mark => mark.id === payment);
        return { date, direction, category, amount: amount(n), ...(platform ? {subscription_platform:platform, subscription_platform_label:label} : {}),
          ...(planned ? {planned:true} : {}), ...(method ? {payment_icon:method.id, payment_label:method.label} : {}) };
      }),
      sync:{state:'never', last_complete_at:null, review_count:0} };
  };
  window.helperOperationsView(document.querySelector('main'), { publicPage: true, period:'2026-12', request, timezone:'Asia/Shanghai' });
}
const body = `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'none'; form-action 'none'; base-uri 'none'"><title>站点收支公开 · 本地预览</title><style>${css}\nbody{padding:16px;margin:0}main,.preview-caption{max-width:980px;margin:0 auto}.preview-caption{font-size:12px;color:#556477;margin-bottom:.75rem}</style></head><body><p class="preview-caption">本地预览 · 全部为虚构示例，可切换年份与月份，不连接真实账本。</p><main></main><script>${view}\n;(${preview.toString()})(${JSON.stringify(entries)});</script></body></html>`;
await mkdir(path.dirname(out), {recursive:true}); await writeFile(out, body); console.log(out);
