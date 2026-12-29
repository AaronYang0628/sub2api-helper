/* Management only. The calendar-month cashbook and the rolling, single-group
 * estimate have different dates and different bases; never combine their totals. */
'use strict';
window.helperBusiness = (() => {
  const muted = 'text-xs text-gray-500 dark:text-gray-400';
  const note = text => el('p', { class: muted }, text);
  const link = (href, title) => el('a', {
    href, class: 'flex shrink-0 items-center gap-1 whitespace-nowrap rounded-lg bg-gray-100 px-2 py-1 text-xs font-semibold text-gray-700 transition-colors hover:bg-gray-200 dark:bg-dark-700 dark:text-gray-300 dark:hover:bg-dark-600',
  }, title, helperIcon('chevronRight', 'h-3 w-3 shrink-0'));

  // OpsConcurrencyCard header and OpsDashboardHeader's compact metric tiles.
  function panel(id, title, icon, action, picker) {
    const dates = el('span', { class: muted });
    const body = el('div', { class: 'grid min-w-0 gap-3', 'aria-live': 'polite' }, note('正在读取…'));
    const header = el('div', { class: 'mb-4 flex shrink-0 flex-wrap items-center justify-between gap-3' },
      el('div', { class: 'business-heading flex flex-wrap items-center gap-x-3 gap-y-1' },
        el('h3', { class: 'flex items-center gap-2 text-sm font-bold text-gray-900 dark:text-white' },
          helperIcon(icon, 'h-4 w-4 shrink-0 business-icon'), title), dates),
      el('div', { class: 'business-actions flex min-w-0 flex-wrap items-center gap-2' }, picker, action));
    const root = el('section', {
      id, 'aria-label': title,
      class: 'business-panel flex min-w-0 flex-col rounded-3xl bg-white p-6 shadow-sm ring-1 ring-gray-900/5 dark:bg-dark-800 dark:ring-dark-700',
    }, header, body);
    return { root, dates, body };
  }

  function tile(label, value, detail) {
    return el('div', { class: 'min-w-0 rounded-xl bg-gray-50 p-3 dark:bg-dark-900' },
      el('dt', { class: 'text-xs font-semibold text-gray-500 dark:text-gray-400' }, label),
      el('dd', { class: 'mt-1 text-lg font-bold text-gray-900 dark:text-white' }, value),
      detail && el('dd', { class: `mt-1 ${muted}` }, detail));
  }
  const tiles = (...children) => el('dl', { class: 'business-tiles grid gap-3' }, children);

  function showCash(panel, data, timezone) {
    const { monthKey, totals, money, signed, basisText } = helperOperationsView.period;
    const period = monthKey(new Date(), timezone);
    const [year, month] = period.split('-').map(Number);
    const end = new Date(Date.UTC(year, month, 0)).toISOString().slice(0, 10);
    panel.dates.textContent = `${period}-01 至 ${end}`;
    try {
      const { income, expense, net, actualExpense, actualNet } = totals(data, true);
      if (data.period !== period || income === null || expense === null || net !== income - expense ||
          (actualNet !== null && (actualExpense === null || actualNet !== income - actualExpense))) {
        panel.body.replaceChildren(note('本月收支汇总不完整或金额不一致，请到运营流水核对。'));
        return;
      }
      const review = data.sync?.review_count;
      panel.body.replaceChildren(
        tiles(tile('已记账收入', money(income), '按实收金额入账'),
          tile('已记账支出（原价）', money(expense), `折后实付 ${money(actualExpense)}`),
          tile('净现金流（原价）', signed(net), `折后净现金流 ${signed(actualNet)}`)),
        note(basisText(data.sync || {}, data.timezone || timezone) + (review > 0 ? ` · 待核对订单 ${review} 笔` : '')
          + '。净现金流是已记账收入减支出，不代表利润。'));
    } catch (_) {
      panel.body.replaceChildren(note('本月收支读取失败，请到运营流水核对。'));
    }
  }

  function estimate(v) {
    const { summaryFigures, baseLabel, subscriptionTerm, present, money, times, knownCount } = helperGroupCosts.estimate;
    if (!v || !Object.hasOwn(v, 'monthly_cny')) return [note(v?.reason || '暂无分组回本估算。')];
    const { base, difference, coverage, suggestion, breakdown } = summaryFigures(v);
    const overhead = v.overhead;
    const actual = money(v.actual_cny), monthly = money(v.monthly_cny);
    // A full estimate omits overhead when there are no eligible payments. A
    // present overhead with a missing share, however, is an unresolved cost.
    const fee = money(base), share = overhead ? money(overhead.share_cny) : '无分摊';
    const conversion = present(v.actual_credits) ? `${v.actual_credits} 额度` +
      (present(v.credits_per_cny) ? ` ÷ ${v.credits_per_cny} 额度/元` : '') : '';
    const term = breakdown.length === 1 ? subscriptionTerm(breakdown[0]) : null;
    const source = v.source === 'paid' ? (term ? `原价 ¥${term}` : '按订阅付款原价分摊')
      : v.source === 'template' ? '按月费模板分摊，非实付' : v.source === 'fixed' ? '按固定月费计算' : '尚未配置基础月费';
    const split = !overhead ? '近 30 天无可分摊支出' : knownCount(overhead) && present(overhead.total_cny)
      ? `原价 ${money(overhead.total_cny)} ÷ ${overhead.group_count} 个公开按量组` : '分摊金额待核对';
    const comparable = !v.reason && [v.actual_cny, v.monthly_cny, v.credits_per_cny].every(present)
      && [v.monthly_cny, v.credits_per_cny].every(value => /[1-9]/.test(value));
    return [
      tiles(tile('全组余额扣费折算', actual, conversion),
        tile(baseLabel(v.source), fee, source),
        tile('运维费用分摊', share, split),
        tile('本组总月费', monthly, !present(v.monthly_cny) ? '' : overhead ? `${fee} + ${share}` : '仅含基础月费'),
        tile('月费覆盖率', comparable ? coverage : '—', comparable ? `${actual} ÷ ${monthly} × 100%` : ''),
        tile('折算差额', comparable ? difference : '—', comparable ? `${actual} − ${monthly}` : '')),
      el('div', { class: 'flex flex-wrap items-center justify-between gap-2 border-t border-gray-100 pt-3 dark:border-dark-700' },
        el('div', { class: 'flex flex-wrap items-center gap-x-3 gap-y-1' },
          el('strong', { class: 'text-sm text-gray-900 dark:text-white' },
            comparable && present(v.break_even_multiplier) ? `理论回本倍率 ${times(v.break_even_multiplier)}` : '回本建议'),
          v.reason ? note(v.reason) : el('span', { class: 'text-sm font-semibold text-gray-900 dark:text-white' }, comparable ? suggestion : '—'),
          present(v.effective_multiplier) && note(`平均收费倍率 ${times(v.effective_multiplier)}`)),
        el('a', { href: '#costs', class: 'business-link flex items-center gap-1 text-xs font-medium' }, helperIcon('cog', 'h-4 w-4'), '成本与定价')),
      note('仅按全组近 30 天余额扣费估算，假设用量不变。折算差额不是现金收入或利润，建议倍率不会自动生效。'),
    ];
  }

  function page({ api, alive, timezone, selection, onSelect, details }) {
    const cash = panel('business-cash', '本月现金收支', 'creditCard', link('#operations', '运营流水'));
    const picker = el('select', { class: 'input business-picker', 'aria-label': '回本估算分组', hidden: true });
    const group = panel('business-group', '近 30 天分组回本', 'chartBar', link('#pricing', '查看完整计算'), picker);
    // The ledger already requests this month's first page. Its summary is
    // period-wide even when the detailed list has an independent paginator.
    let cashRead = 0;
    async function readLedger(query) {
      const currentMonth = query.get('period') === helperOperationsView.period.monthKey(new Date(), timezone);
      const ticket = currentMonth ? ++cashRead : null;
      try {
        const data = await api(`/operations?${query}`);
        if (ticket === cashRead && alive()) showCash(cash, data, timezone);
        return data;
      } catch (error) {
        if (ticket === cashRead && alive()) showCash(cash, null, timezone);
        throw error;
      }
    }
    function refreshCash() {
      const period = helperOperationsView.period.monthKey(new Date(), timezone);
      return readLedger(new URLSearchParams({ period, page: 1, page_size: 1 })).catch(() => {});
    }
    let sequence = 0;
    async function loadGroup(id) {
      const current = ++sequence;
      details.loading(id);
      if (id) picker.value = id;
      group.body.replaceChildren(note('正在读取分组用量…'));
      group.dates.textContent = '';
      try {
        const data = await api(`/analytics/models${id ? `?group_id=${encodeURIComponent(id)}` : ''}`, 'GET', undefined,
          { headers: { 'X-Locale': launchParams.get('lang') || document.documentElement.lang || 'zh-CN' } });
        if (!alive() || current !== sequence) return;
        const selected = String(data.group_id ?? '');
        if (!Array.isArray(data.groups) || (id && id !== selected) ||
            (data.groups.length && !data.groups.some(row => String(row.id) === selected))) {
          details.failed('分组与统计结果不一致，请重新选择分组。');
          group.body.replaceChildren(note('分组与统计结果不一致，请重新选择分组。'));
          return;
        }
        picker.replaceChildren(...data.groups.map(row => el('option', { value: String(row.id) }, row.name || `分组 #${row.id}`)));
        picker.hidden = !data.groups.length;
        details.show(data, selected);
        if (picker.hidden) {
          group.body.replaceChildren(note('暂无可用于价格统计的公开按量分组。'));
          return;
        }
        picker.value = selected;
        onSelect(selected);
        const { start_date: start, end_date: end } = data;
        if (![start, end].every(day => /^\d{4}-\d{2}-\d{2}$/.test(day)) || Date.parse(end) - Date.parse(start) !== 29 * 86400000) {
          group.body.replaceChildren(note('分组用量统计期间不完整，无法估算回本倍率。'));
          return;
        }
        group.dates.textContent = `${start} 至 ${end}`;
        group.body.replaceChildren(...estimate(data.group_estimate));
      } catch (error) {
        if (!alive() || current !== sequence) return;
        // A remembered group can lose eligibility. Only the server can pick its replacement.
        if (id && error.status === 403) { onSelect(''); return loadGroup(''); }
        details.failed(errorText(error));
        group.body.replaceChildren(note('暂时无法读取分组用量，请稍后重试。'));
      }
    }
    picker.addEventListener('change', () => { if (alive()) loadGroup(picker.value); });
    loadGroup(selection);
    return { cash: cash.root, group: group.root, loadGroup, readLedger, refreshCash };
  }
  return { page };
})();
