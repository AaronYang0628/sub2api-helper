'use strict';
// The bound site's calendar and ledger determine the next occurrence. The preview is not a payment.
function costScheduleControl(item, period, paidDate, paidTime) {
  const toggle = el('input', { type: 'checkbox', name: 'recurring', checked: item?.recurring === true });
  const caption = el('span', {});
  const today = Object.fromEntries(new Intl.DateTimeFormat('en-US', { month: 'numeric', day: 'numeric', timeZone: state.status.timezone || 'Asia/Shanghai' })
    .formatToParts(new Date()).map(part => [part.type, part.value]));
  const options = (n, label) => Array.from({ length: n }, (_, i) => el('option', { value: String(i + 1) }, `${i + 1} ${label}`));
  const day = el('select', { name: 'billing_day' }, options(31, '日'));
  const month = el('select', { name: 'billing_month' }, options(12, '月'));
  const annual = () => period.value === 'year';
  const eligible = () => annual() || period.value === 'month';
  const enabled = () => eligible() && toggle.checked;
  const existingPlan = !!item?.billing_day;
  const lockedDate = () => enabled() || existingPlan;
  const defaultMonth = () => String(Number(item?.billing_month || paidDate.value.slice(5, 7) || today.month));
  const defaultDay = () => String(Number(item?.billing_day || paidDate.value.slice(8, 10) || today.day));
  month.value = defaultMonth(); day.value = defaultDay();
  const monthField = field('续费月份', month), dayLabel = el('span', {});
  const dayField = el('label', { class: 'field' }, dayLabel, day);
  const next = el('p', { class: 'caption', role: 'status' }), hint = el('small', {});
  const details = el('div', { class: 'field' }, monthField, dayField, next, hint);
  const root = el('div', { class: 'field' }, el('label', { class: 'inline-flex items-center gap-2' }, toggle, caption), details,
    existingPlan ? el('small', {}, '已有计划的周期不可更换；如需改频率，请停用原计划并新增成本项。') : null);
  period.disabled = existingPlan;
  const schedule = () => ({ billing_day: Number(day.value), ...(annual() ? { billing_month: Number(month.value) } : {}) });
  let requestId = 0, result = '', error = '', dayChosen = existingPlan, monthChosen = !!item?.billing_month;
  function display() {
    const fields = root.closest('form')?.elements;
    const amount = fields?.original_amount;
    const currency = fields?.currency?.value;
    const canSchedule = !!amount?.value && amount.validity.valid && ['CNY', 'USD'].includes(currency);
    toggle.disabled = !toggle.checked && !canSchedule;
    toggle.title = toggle.disabled ? '请先填写有效的原币金额并选择币种' : '';
    next.textContent = !enabled() ? '' : error || (!result ? '正在确认下次记账日…' : `下次记账：${result}${canSchedule ? ` · ${currency === 'USD' ? 'US$' : '¥'}${amount.value}` : ''}`);
  }
  async function update() {
    const id = ++requestId;
    if (!eligible()) toggle.checked = false;
    caption.textContent = annual() ? '每年自动记账' : '每月自动记账';
    dayLabel.textContent = annual() ? '续费日' : '每月记账日';
    day.setAttribute('aria-label', dayLabel.textContent);
    hint.textContent = annual() ? '每年续费日整笔登记，不按月分摊，不发起扣款。2 月 29 日在平年按 2 月 28 日登记。'
      : '只登记支出，不发起扣款。短月取月末，已入账的月份不重复登记。';
    root.hidden = !eligible(); details.hidden = !enabled(); day.disabled = !enabled();
    monthField.hidden = !annual(); month.disabled = !annual() || !enabled();
    // A leap-year calendar allows 02-29 without offering impossible dates such as 04-31.
    const max = annual() ? [31,29,31,30,31,30,31,31,30,31,30,31][Number(month.value) - 1] : 31;
    for (const opt of day.options) opt.disabled = Number(opt.value) > max;
    if (Number(day.value) > max) day.value = String(max);
    paidDate.disabled = lockedDate(); paidDate.required = !paidDate.disabled && (period.value === 'day' || !!item?.entry_id);
    paidTime.disabled = paidDate.disabled || !paidDate.value;
    result = ''; error = ''; display();
    if (!enabled()) return;
    try {
      const data = await api('/operations/cost-items/preview-schedule', 'POST', { ...(item?.cost_id ? { cost_id: item.cost_id } : {}), ...schedule() });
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
    if (enabled() && !dayChosen) day.value = defaultDay();
    if (enabled() && !monthChosen) month.value = defaultMonth();
    update();
  });
  day.addEventListener('change', () => { dayChosen = true; update(); });
  month.addEventListener('change', () => { monthChosen = true; update(); });
  period.addEventListener('change', () => { toggle.checked = false; update(); });
  paidDate.addEventListener('input', () => { paidTime.disabled = !paidDate.value; });
  queueMicrotask(() => { root.closest('form')?.addEventListener('input', display); update(); });
  return { root, values() {
    if (enabled() && !result) throw new Error(error || '请等待记账日期确认后再保存');
    if (enabled()) return { recurring: true, ...schedule() };
    if (item?.billing_month) return { recurring: false, billing_month: item.billing_month };
    return item?.recurring ? { recurring: false } : {};
  }, paymentDate() { return lockedDate() ? item?.paid_at || null : paidDate.value || null; } };
}
