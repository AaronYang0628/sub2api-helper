'use strict';
// The server uses the bound site's calendar and already booked periods. Never predict a
// charge locally, and do not allow a stale preview to replace a different day or editor.
function monthlyCostControl(item, period, paidDate) {
  const toggle = el('input', { type: 'checkbox', name: 'recurring', checked: item?.recurring === true });
  const today = new Intl.DateTimeFormat('en-US', { day: 'numeric', timeZone: state.status.timezone || 'Asia/Shanghai' }).format(new Date());
  const startDay = Number(item?.billing_day || item?.paid_at?.slice(8, 10) || today);
  const day = el('select', { name: 'billing_day', 'aria-label': '每月记账日' },
    Array.from({ length: 31 }, (_, i) => el('option', { value: String(i + 1) }, `${i + 1} 日`)));
  day.value = String(startDay);
  const next = el('p', { class: 'caption', role: 'status' });
  const details = el('div', { class: 'field' }, field('每月记账日', day), next,
    el('small', {}, '只登记支出，不发起扣款。短月取月末，已入账的月份不重复登记。'));
  const root = el('div', { class: 'field' }, el('label', { class: 'inline-flex items-center gap-2' }, toggle, '每月自动记账'), details);
  let requestId = 0, result = '', error = '', dayChosen = !!item?.billing_day;
  const enabled = () => period.value === 'month' && toggle.checked;
  const lockedDate = () => enabled() || !!item?.billing_day;
  function display() {
    const fields = root.closest('form')?.elements;
    const amount = fields?.original_amount;
    const currency = fields?.currency?.value;
    const canSchedule = !!amount?.value && amount.validity.valid && ['CNY', 'USD'].includes(currency);
    // A temporarily invalid amount must not silently turn off an existing schedule.
    toggle.disabled = !toggle.checked && !canSchedule;
    toggle.title = toggle.disabled ? '请先填写有效的原币金额并选择币种' : '';
    next.textContent = !enabled() ? '' : error || (!result ? '正在确认下次记账日…' : `下次记账：${result}${canSchedule ? ` · ${currency === 'USD' ? 'US$' : '¥'}${amount.value}` : ''}`);
  }
  async function update() {
    const id = ++requestId;
    if (period.value !== 'month') toggle.checked = false;
    root.hidden = period.value !== 'month'; details.hidden = !enabled(); day.disabled = !enabled();
    paidDate.disabled = lockedDate(); paidDate.required = !paidDate.disabled && (period.value === 'day' || !!item?.entry_id);
    result = ''; error = ''; display();
    if (!enabled()) return;
    try {
      const data = await api('/operations/cost-items/preview-schedule', 'POST', { ...(item?.cost_id ? {cost_id: item.cost_id} : {}), billing_day: Number(day.value) });
      if (id !== requestId) return;
      if (typeof data?.next_due !== 'string') throw new Error('无法读取下次记账日');
      result = data.next_due;
    } catch (failure) {
      if (id !== requestId) return;
      error = `无法确认记账日：${errorText(failure)}`;
    }
    display();
  }
  toggle.addEventListener('change', () => {
    if (enabled() && !dayChosen) day.value = String(Number(paidDate.value.slice(8, 10) || startDay));
    update();
  });
  day.addEventListener('change', () => { dayChosen = true; update(); });
  period.addEventListener('change', update);
  queueMicrotask(() => { root.closest('form')?.addEventListener('input', display); update(); });
  return { root, values() {
    if (enabled() && !result) throw new Error(error || '请等待记账日期确认后再保存');
    if (!enabled() && !item?.recurring) return {};
    return enabled() ? { recurring: true, billing_day: Number(day.value) } : { recurring: false };
  }, paymentDate() { return lockedDate() ? item?.paid_at || null : paidDate.value || null; } };
}
