'use strict';
// Loaded only in the Helper management console. A preview does not write to the cashbook.
function openBillImport(refresh) {
  const file = el('input', { type: 'file', accept: '.csv,.xlsx', required: true });
  modal('导入账单', [field('账单文件', file, '支付宝、微信交易账单或点单助手订单导出；先预览，再选择要入账的记录。')], async form => {
    const selected = file.files[0];
    if (!selected || selected.size > 4 * 1024 * 1024) throw new Error('请选择不超过 4 MiB 的账单。');
    const preview = await api('/operations/import/preview', 'POST', selected);
    if (!editor.open || !editor.contains(form)) return;
    editor.close();
    showBillPreview(preview, refresh);
  }, '预览账单', false);
}

function showBillPreview(preview, refresh) {
  const formats = { alipay: '支付宝', wechat: '微信', ordering_assistant: '点单助手' };
  const states = { ready: '可入账', duplicate: '重复', skipped: '跳过' };
  const summary = el('p', { class: 'caption', role: 'status' });
  const records = preview.rows.map(item => ({ item, selected: false }));
  const selectable = r => r.item.state === 'ready';
  const bulk = el('input', { type: 'checkbox', onchange: event => {
    for (const r of records) if (r.item.state === 'ready' && selectable(r)) r.selected = event.target.checked;
    draw();
  } });
  const body = el('div'), step = 20; let page = 0, submit;
  const pages = Math.max(1, Math.ceil(records.length / step));
  const count = state => records.filter(r => r.item.state === state).length;
  const valid = value => /^\d{1,10}(\.\d{1,2})?$/.test(value) && Number(value) > 0 && Number(value) <= 1000000000;
  const totalText = cents => `${Math.floor(cents / 100)}.${String(cents % 100).padStart(2, '0')}`;
  function update() {
    const chosen = records.filter(r => r.selected), ready = records.filter(r => r.item.state === 'ready' && selectable(r));
    const totals = { income: 0, expense: 0 }; let missing = false;
    for (const r of chosen) {
      const amount = String(r.item.amount);
      if (!valid(amount)) { missing = true; continue; }
      const [whole, fraction = ''] = amount.split('.'); totals[r.item.direction] += Number(whole) * 100 + Number(fraction.padEnd(2, '0'));
    }
    bulk.checked = !!ready.length && ready.every(r => r.selected); bulk.indeterminate = !bulk.checked && ready.some(r => r.selected); bulk.disabled = !ready.length;
    summary.textContent = `已选 ${chosen.length} 笔 · 收入 ¥${totalText(totals.income)} · 支出 ¥${totalText(totals.expense)}${missing ? ' · 请填写核实的实付金额' : ''}`;
    if (submit) submit.disabled = !chosen.length || missing;
  }
  function draw() {
    body.replaceChildren(records.length ? table(['选择', '日期', '收支', '账单金额（元）', '处理'], records.slice(page * step, (page + 1) * step).map((r, i) => {
      const item = r.item, canSelect = selectable(r);
      const check = el('input', { type: 'checkbox', checked: r.selected, disabled: !canSelect, 'aria-label': `选择第 ${page * step + i + 1} 笔` });
      check.addEventListener('change', () => { r.selected = check.checked; update(); });
      return row([check, [item.date, item.paid_time].filter(Boolean).join(' ') || '—', { income: '收入', expense: '支出' }[item.direction] || '—', item.amount == null ? '—' : String(item.amount),
        el('div', {}, states[item.state] || '跳过', item.reason ? el('p', { class: 'caption' }, item.reason) : null)]);
    })) : empty('没有可导入的记录'), pages > 1 ? el('div', { class: 'button-group' },
      button('上一页', () => { page--; draw(); }, 'small', { disabled: page === 0 }), el('span', {}, `${page + 1} / ${pages}`),
      button('下一页', () => { page++; draw(); }, 'small', { disabled: page + 1 === pages })) : '');
    update();
  }
  submit = modal('确认账单导入', [el('p', {}, `${formats[preview.format] || '账单'} · ${Object.entries(states).map(([key, label]) => `${label} ${count(key)} 笔`).join(' · ')}`),
    el('label', {}, bulk, ' 选择全部可入账记录'), body, summary], async () => {
    const rows = records.filter(r => r.selected && selectable(r)).map(r => ({ key: r.item.key }));
    if (!rows.length) throw new Error('请先选择入账记录。');
    const result = await api('/operations/import/confirm', 'POST', { preview_id: preview.preview_id, rows });
    toast(`已导入 ${result.imported} 笔流水`); await refresh();
  }, '确认入账', false);
  draw();
}
