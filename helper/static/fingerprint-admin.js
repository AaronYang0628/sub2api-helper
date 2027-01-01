'use strict';

// A sibling of the gallery, with its own loading, filters and confirmation lifecycle.
function fingerprintAdminPage() {
  const version = generation, signal = pageAbort.signal;
  const labels = { disable: '停用验证', resume: '恢复原计划', release: '解除隔离' };
  const methods = { text: '文字指纹', image: '图片指纹', double: '两轮文字复测' };
  const protocols = { responses: 'Responses', cc: 'Chat Completions', message: 'Messages', gemini: 'Gemini' };
  const search = input('fp_search', '', 'search', { 'aria-label': '搜索账号、模型、策略或阈值', placeholder: '搜索账号、模型、策略或阈值…' });
  const filter = el('select', { class: 'input mail-history-filter', 'aria-label': '指纹验证状态' });
  const summary = el('span', { role: 'status' });
  const tools = el('div', { class: 'toolbar', hidden: true }, el('div', { class: 'search' }, search), filterControl(filter));
  const feedback = el('div', { role: 'status' }), list = el('div'), pager = el('div');
  const panel = card('指纹检测汇总与管理', summary, [tools, feedback, list, pager]);
  panel.id = 'fingerprint-admin';
  const alive = () => version === generation && !signal.aborted && authorized;
  const date = value => value ? fmtTime(value) : '—';
  const confidence = result => Number.isFinite(result?.probability) ? `${+(result.probability * 100).toFixed(6)}%` : '—';
  const strategy = a => a.strategy ?? 'pessimistic';
  const policy = a => `${strategy(a) === 'optimistic' ? '乐观' : '悲观'} · 阈值 ${a.threshold ?? 95}%`;
  const scheduled = a => native && a.enabled && !a.needs_reselection && !a.isolated;
  // A manual test may replace last without changing the scheduled streak.
  const recheck = a => scheduled(a) && !a.rechecking && (a.streak === 1 || a.streak === 2);
  const skipped = a => scheduled(a) && !a.running && a.last_skip && (!a.last || Date.parse(a.last_skip.at) > Date.parse(a.last.at));
  const uncertain = a => a.stop_unconfirmed || ['partial', 'failed', 'needs_review'].includes(a.alert?.status);
  const priority = a => a.isolated || uncertain(a) ? 0 : recheck(a) || a.needs_reselection || a.last?.status === 'error' || a.last?.status === 'failed' ? 1
    : a.running || scheduled(a) ? 2 : a.model || a.last ? 3 : 4;
  const filters = [
    ['all', '全部账号', () => true], ['enabled', '验证已启用', scheduled], ['recheck', '待复测', recheck], ['isolated', '已隔离', a => a.isolated],
    ['review', '待核对', uncertain], ['skipped', '最近跳过', skipped], ['error', '无有效结果', a => a.last?.status === 'error'],
    ['failed', '未通过', a => a.last?.status === 'failed'], ['running', '验证中', a => a.running],
    ['paused', '待重选模型', a => a.needs_reselection], ['off', '验证未启用', a => (!a.enabled || !native) && !a.isolated],
    ['pessimistic', '悲观策略', a => a.model && strategy(a) === 'pessimistic'], ['optimistic', '乐观策略', a => a.model && strategy(a) === 'optimistic'],
  ];
  let rows = [], page = 1, size = 10, busy = false, canOpen = false, native = false;
  const badge = a => a.isolated ? pill(a.stop_unconfirmed ? '隔离 · 停调度待确认' : '已隔离', 'red')
    : a.needs_reselection ? pill('待重选模型', 'amber') : a.rechecking ? pill(`复测中 · ${a.streak}/3`, 'blue')
    : recheck(a) ? pill(`待复测 · ${a.streak}/3`, 'amber')
    : a.enabled ? pill(native ? '已启用' : '增强已关闭', native ? 'blue' : 'amber')
    : pill(a.model ? '已停用' : '未启用');
  function resultBadge(last) {
    if (!last) return '暂无记录';
    const source = last.manual === true ? '试测' : last.manual === false ? '定时' : '';
    if (last.status === 'passed') return pill(source + '通过', 'green');
    if (last.status === 'recheck') return pill(source + '异常', 'amber');
    if (last.status === 'failed') return pill(source + '未通过', 'red');
    return pill(source + '无有效结果', 'amber');
  }
  function openAccount(a) {
    if (!canOpen) return null;
    const label = a.resource ? '检查资源与试测' : a.model ? '配置与试测' : '新建与试测';
    return el('a', { href: `/admin/accounts#helper-fingerprint-${a.account_id}`, class: 'button small link',
      target: '_blank', rel: 'noopener noreferrer', title: '打开原站账号的定时指纹验证，不自动发起请求' }, label);
  }
  function routingStatus(a) {
    if (a.dispatch_block) return a.dispatch_block.reason;
    if (a.schedulable === false) return '未调度';
    if (a.status === 'active' && a.schedulable === true) return a.isolated ? '原站开关仍开启' : '调度开启';
    return a.status === 'error' ? '账号异常' : ['inactive', 'disabled'].includes(a.status) ? '账号停用' : '调度未知';
  }
  function details(a) {
    const last = a.last, until = a.dispatch_block?.until;
    const plan = [['当前计划', badge(a)], ['计划模型', a.model || '未配置'], ['当前策略', a.model ? policy(a) : '—'],
      [recheck(a) ? '下次复测时间' : '下次计划时间', a.rechecking ? '复测结束后确定' : date(a.next_at)]];
    if (a.model && a.strategy === 'optimistic') plan.push(['当前连续异常', `${a.streak ?? 0}/3`]);
    const history = [['请求模型', last?.model || (last ? '未记录' : '—')], ['识别模型', last?.prediction || '—'], ['识别置信度', confidence(last)],
      ['本次协议 / 方法', [protocols[last?.api], methods[last?.method]].filter(Boolean).join(' · ') || '—'],
      ['验证时间', date(last?.at)], ['轮次 / 耗时', [last?.round && `第 ${last.round} 轮`, Number.isFinite(last?.elapsed_ms) && `${+(last.elapsed_ms / 1000).toFixed(2)} 秒`].filter(Boolean).join(' · ') || '—']];
    if (['pessimistic', 'optimistic'].includes(last?.strategy) && Number.isInteger(last.threshold) && last.threshold >= 1 && last.threshold <= 100) {
      history.push(['当次策略', policy(last)]);
      if (!last.manual && last.strategy === 'optimistic' && Number.isInteger(last.streak)) history.push(['当次连续异常', `${last.streak}/3`]);
    }
    const grid = fields => el('dl', { class: 'detail-grid' }, fields.map(([key, value]) => el('div', { class: 'detail-item' }, el('dt', {}, key), el('dd', {}, value))));
    const close = () => editor.close();
    const content = el('div', { class: 'dialog-body fp-detail' },
      a.isolated && notice(a.stop_unconfirmed ? 'Helper 已隔离，原站停调度尚未确认，请立即核对！' : '已隔离，停用验证不会解除隔离。', 'error'),
      a.dispatch_block && notice(`当前调度：${routingStatus(a)}${until ? `，本次限制截至 ${date(until)}` : ''}。${a.isolated ? '' : '原站不可调度时，Helper 不发起指纹检测。'}`, 'warning'),
      a.needs_reselection && notice('旧计划已暂停，请在原站重新选择模型并保存。', 'warning'),
      a.resource && !a.resource.ready && notice('专属测试资源未就绪，请在原站核对。', 'warning'),
      grid(plan),
      recheck(a) && notice('尚未隔离。每次异常后间隔 10 分钟复测，连续 3 次异常才停止调度。', 'warning'),
      a.running && notice('正在验证，下方为上一次已完成的记录。'),
      el('h3', {}, '最近一次验证'),
      last ? el('div', { class: 'fp-reason' }, resultBadge(last), last.message, last.manual && '本次试测不影响调度或连续异常次数。') : '暂无记录',
      last && grid(history),
      a.last_skip && el('p', { class: 'caption' }, `最近跳过：${date(a.last_skip.at)} · ${a.last_skip.message}`),
      a.alert && notice(`最近隔离告警：${a.alert.message}（已发送 ${a.alert.sent}/${a.alert.total}）`, uncertain(a) ? 'warning' : a.alert.status === 'sent' ? 'success' : ''),
      !canOpen && el('p', { class: 'caption' }, '新建、修改或立即验证，请前往原站「账号管理 → 定时 → 定时指纹验证」。'));
    editor.replaceChildren(el('div', { class: 'dialog-header' }, el('h2', {}, `指纹检测详情 · #${a.account_id}`),
      button('✕', close, 'ghost', { 'aria-label': '关闭' })), content,
      el('div', { class: 'dialog-footer' }, openAccount(a), button('完成', close, 'primary')));
    editor.showModal();
  }
  async function change(a, action) {
    if (busy || loading || !alive()) return;
    const base = `/fingerprints/${a.account_id}`;
    busy = true;
    list.inert = true;
    let confirming = false;
    try {
      const preview = await api(base + '/preview', 'POST', { action, version: a.version }, { signal });
      if (!alive() || !panel.isConnected) return;
      if (!preview?.token || !preview.message) throw new Error('未能取得确认信息，请重试');
      if (!confirm(`${labels[action]} · ${a.account_name} #${a.account_id}\n${a.model || ''}\n${preview.message}`)) return;
      confirming = true;
      const result = await api(base + '/confirm', 'POST', { token: preview.token });
      if (!alive()) return;
      if (result?.ok !== true) throw new Error('操作结果待核对');
      toast(`${labels[action]}成功`);
      await load();
    } catch (error) {
      if (!alive()) return;
      toast(confirming && (!error.status || error.status >= 500) ? '操作结果未确认，请核对当前状态，勿重复提交。' : errorText(error), true);
      await load();
    } finally { busy = false; list.inert = false; }
  }
  function accountRow(a) {
    const last = a.last;
    const plan = a.model ? `${methods[a.method] || '—'} · ${a.interval_minutes} 分钟` : '';
    const caption = text => el('span', { class: 'secondary' }, text);
    const account = el('div', { class: 'fp-account' }, nameCell(a.account_name, `#${a.account_id}`), helperPlatformBadge(a.platform));
    const routing = el('span', { class: 'secondary whitespace-normal max-w-40' }, routingStatus(a));
    const actions = el('div', { class: 'button-group' }, button('详情', () => details(a), 'small link'), openAccount(a),
      a.actions.filter(x => Object.hasOwn(labels, x)).map(x => button(labels[x], () => change(a, x), `small link${x === 'disable' ? ' danger' : ''}`)));
    const result = el('div', { class: 'fp-result' }, a.running ? pill('正在验证', 'blue') : resultBadge(last),
      !a.running && last && caption(last.message), !a.running && last && caption([last.prediction, Number.isFinite(last.probability) && confidence(last)].filter(Boolean).join(' · ')),
      uncertain(a) && a.alert && caption(pill('告警待核对', 'amber')));
    const tr = row([account, [badge(a), a.isolated && a.streak === 3 && caption('连续异常 3/3'), routing],
      [nameCell(a.model || '—', plan), a.model && caption(policy(a))], result,
      [date(last?.at), caption(a.rechecking ? '下次：复测结束后确定' : `${recheck(a) ? '下次复测' : '下次'}：${date(a.next_at)}`),
        skipped(a) && caption('本轮已跳过')], actions]);
    tr.dataset.fpAccount = a.account_id;
    return tr;
  }
  function paint() {
    const matches = filters.find(([key]) => key === filter.value)[2];
    const query = search.value.trim().toLowerCase();
    const items = rows.filter(a => matches(a) && `#${a.account_id} ${a.account_name} ${a.model || ''} ${a.model ? policy(a) : ''} ${a.last?.model || ''} ${a.last?.prediction || ''}`.toLowerCase().includes(query));
    const pages = Math.max(1, Math.ceil(items.length / size));
    page = Math.min(page, pages);
    const start = (page - 1) * size;
    list.replaceChildren(items.length ? table(['账号', '验证 / 调度', '计划模型 / 策略', '最近结果', '上次 / 下次验证', '操作'], items.slice(start, start + size).map(accountRow)) : empty(rows.length ? '没有匹配的账号' : '暂无可见账号'));
    pager.replaceChildren();
    if (!items.length) return;
    const turn = n => { page = n; paint(); };
    const sizes = el('select', { 'aria-label': '每页账号数', onchange: () => { size = Number(sizes.value); turn(1); } },
      [10, 20, 50].map(n => el('option', { value: n }, `${n} 条/页`)));
    sizes.value = size;
    const arrow = (label, to, prev) => el('button', { type: 'button', 'aria-label': label, disabled: to < 1 || to > pages, onclick: () => turn(to) },
      helperIcon('chevronRight', 'table-page-chevron' + (prev ? ' table-page-chevron-previous' : '')));
    pager.append(el('div', { class: 'table-pagination' }, el('div', { class: 'table-pagination-info' }, `共 ${items.length} 个账号`, sizes),
      el('nav', { class: 'table-page-nav', 'aria-label': '指纹检测分页' }, arrow('上一页', page - 1, true),
        el('span', { class: 'table-page-numbers' }, pageNumbers(page, pages).map(n => typeof n === 'number'
          ? el('button', { type: 'button', 'aria-current': page === n ? 'page' : null, onclick: () => turn(n) }, n)
          : el('span', { class: 'table-page-ellipsis' }, n))), arrow('下一页', page + 1, false))));
  }
  // Follow in-flight work only while this section is on screen. Reading the full
  // directory every few seconds on an idle gallery page would be expensive.
  let loading = false, timer, visible = false;
  function follow() {
    clearTimeout(timer);
    if (!visible || document.hidden || !alive() || !rows.some(a => a.running || ['queued', 'sending'].includes(a.alert?.status))) return;
    timer = setTimeout(() => {
      if (busy || editor.open || list.contains(document.activeElement) || pager.contains(document.activeElement)) follow();
      else load();
    }, 15000);
  }
  async function load() {
    if (loading || !alive()) return;
    clearTimeout(timer);
    loading = true;
    panel.setAttribute('aria-busy', 'true');
    summary.textContent = '正在核对账号和验证计划…';
    try {
      const data = await api('/fingerprints');
      if (!alive()) return;
      if (!Array.isArray(data?.items) || data.items.some(a => !Number.isSafeInteger(a?.account_id) || a.account_id < 1 || !Array.isArray(a.actions))) throw new Error('指纹检测汇总不完整');
      native = data.native_ui === true;
      rows = data.items.sort((a, b) => priority(a) - priority(b));
      canOpen = native && (data.site_origin === location.origin || window.frameElement?.hasAttribute('data-helper-setup'));
      const counts = filters.map(([, label, matches]) => `${label} ${rows.filter(matches).length}`);
      summary.textContent = counts.slice(0, 7).join(' · ');
      const selected = filter.value;
      filter.replaceChildren(...filters.map(([key], i) => el('option', { value: key }, counts[i])));
      filter.value = selected || 'all';
      tools.hidden = false;
      feedback.replaceChildren();
      if (!canOpen) feedback.append(el('p', { class: 'caption' }, native ? '新建、编辑与试测请前往原站「账号管理 → 定时 → 定时指纹验证」。' : '原生页面增强未启用，当前仅供查看。'));
      paint();
      follow();
    } catch (error) {
      if (!alive()) return;
      rows = [];
      summary.textContent = '未能取得完整状态';
      tools.hidden = true;
      list.replaceChildren(); pager.replaceChildren();
      feedback.replaceChildren(notice(errorText(error), 'error'), button('重试', load, 'small'));
    } finally { loading = false; panel.removeAttribute('aria-busy'); }
  }
  search.oninput = filter.onchange = () => { page = 1; paint(); };
  const observer = new IntersectionObserver(([entry]) => { visible = entry.isIntersecting; follow(); });
  observer.observe(panel);
  signal.addEventListener('abort', () => { clearTimeout(timer); observer.disconnect(); }, { once: true });
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && !busy && panel.isConnected && !editor.open) load();
    else follow();
  }, { signal });
  load();
  return [panel];
}
