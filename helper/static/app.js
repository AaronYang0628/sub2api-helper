'use strict';
const ADMIN_API = '/_helper/api/admin';
const launchParams = new URLSearchParams(location.search);
const sourceHostHint = launchParams.get('src_host') || '';
const requestedTheme = launchParams.get('theme');
if (requestedTheme === 'dark' || requestedTheme === 'light') { document.documentElement.dataset.theme = requestedTheme; document.documentElement.classList.toggle('dark', requestedTheme === 'dark'); }
// Embedded user JWTs are never used to authenticate management operations.
history.replaceState(null, '', location.pathname + location.hash);
const isNativeConsole = location.pathname.endsWith('/console');
const SESSION_KEY = isNativeConsole ? 'helper_native_console_session' : 'helper_setup_session';
function readSession() { try { return sessionStorage.getItem(SESSION_KEY) || ''; } catch (_) { return ''; } }
function saveSession(value) { try { if (value) sessionStorage.setItem(SESSION_KEY, value); else sessionStorage.removeItem(SESSION_KEY); } catch (_) { /* Browser may block storage in an iframe; memory still works. */ } }
const $ = (selector, root = document) => root.querySelector(selector);
const main = $('#main');
const editor = $('#editor');
// CustomPageView owns the outer card, padding and floating link. Only a live,
// same-origin setup document can opt its own frame into the native adapter.
function embedSetup() {
  if (window === window.top || location.pathname !== '/_helper/setup') return;
  const frame = window.frameElement;
  const official = frame?.matches('#app main > .custom-page-layout > .card > .custom-embed-shell > iframe.custom-embed-frame')
    && /^\/custom\/[^/]+\/?$/.test(window.parent.location.pathname);
  const hasOpen = official && frame.parentElement.querySelector(':scope > a.custom-open-fab');
  document.body.classList.add('setup-in-frame');
  if (!official || window.parent.getComputedStyle(frame).getPropertyValue('--helper-setup-host').trim() !== '1') {
    // No native styles, older host or cross-origin embedding. Leave its controls alone.
    if (hasOpen || !official) document.body.classList.add('setup-with-fab');
    return;
  }
  if (hasOpen) {
    const link = el('a', { class: 'settings-open', title: '新窗口打开', 'aria-label': '新窗口打开', target: '_blank', rel: 'noopener noreferrer' }, helperIcon('externalLink'));
    link.href = '/_helper/setup';
    $('.settings-tabs-shell').append(link);
  }
  const attach = () => frame.setAttribute('data-helper-setup', '');
  attach();
  window.addEventListener('pagehide', () => frame.removeAttribute('data-helper-setup'));
  window.addEventListener('pageshow', attach);
}
const dayNames = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];
// The first item is the landing page; old hash links retain their original task.
const views = [
  ['rules', '用户运营', 'users'], ['schedules', '账号与分组', 'database'],
  ['analytics', '智商检测', 'sparkles'], ['rewards', '排名与奖励', 'trophy'],
  ['business', '站点经营', 'chartBar'], ['modules', '功能与菜单', 'grid'],
  ['appearance', '外观', 'sun'], ['system', '运行与系统', 'shield'],
];
let activePage = '', pageController, pageAbort;
let token = readSession();
let configured = false;
let authorized = Boolean(token);
let sessionChecked = isNativeConsole;
// A missing sessionStorage token can still mean a valid HttpOnly session.
// Only a deliberate click in the system panel opens the replacement form.
let showCredentialForm = false;
const state = { status: {}, accounts: [], users: [], rules: [], modules: {} };
let generation = 0;
let toastTimer;
let operationsView;
function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  Object.entries(attrs || {}).forEach(([key, value]) => {
    if (value === undefined || value === null || value === false) return;
    if (key === 'class') node.className = value;
    else if (key === 'text') node.textContent = value;
    else if (key === 'checked' || key === 'disabled' || key === 'value') node[key] = value;
    else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? '' : value);
  });
  children.flat(Infinity).forEach(child => {
    if (child !== undefined && child !== null && child !== false) node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  });
  return node;
}
function button(text, action, kind = '', attrs = {}) {
  const symbols = { '↻': 'refresh', '＋': 'plus', '✉': 'mail', '✕': 'x' };
  const first = typeof text === 'string' ? text.trim()[0] : '';
  const iconName = symbols[first];
  return el('button', { type: 'button', class: `button ${kind}`, onclick: action, ...attrs }, iconName ? helperIcon(iconName) : null, typeof text === 'string' ? text.replace(/^[↻＋✉✕]\s*/, '').replace(/\s*→$/, '') : text);
}
function pill(text, kind = '') { return el('span', { class: `pill ${kind}` }, text); }
// Row tints. The server names a tone and the stylesheet owns the colours; templates and the balance rule pick one by name.
const tones = { gray: '灰色', yellow: '黄色', green: '绿色', red: '红色', blue: '蓝色' };
const tonePills = { gray: '', yellow: 'amber', green: 'green', red: 'red', blue: 'blue' };
function toneSelect(name, value) { return el('select', { name }, Object.entries(tones).map(([key, label]) => el('option', { value: key, ...(key === value ? { selected: true } : {}) }, label))); }
function swatch(tone) { return el('span', { class: 'tone-swatch', 'data-tone': tone, title: tones[tone] || tone }); }
function notice(text, kind = '') { return el('div', { class: `notice ${kind}` }, helperIcon(kind === 'error' ? 'exclamationCircle' : 'infoCircle', 'notice-icon'), el('span', {}, text)); }
function empty(title, text = '') { return el('div', { class: 'empty' }, helperIcon('inbox', 'empty-icon'), el('strong', {}, title), text ? el('p', {}, text) : null); }
function fmtTime(value) { if (!value) return '暂无记录'; const d = new Date(value); return Number.isNaN(d.getTime()) ? String(value) : d.toLocaleString('zh-CN', { hour12: false }); }
function autoRuleName(prefix, suffix, limit = 100) {
  const cleanPrefix = String(prefix || '').trim();
  if ((cleanPrefix + suffix).length <= limit) return cleanPrefix + suffix;
  return cleanPrefix.slice(0, Math.max(1, limit - suffix.length - 1)).trimEnd() + '…' + suffix;
}
function errorText(error) { return error?.message || String(error); }
function toast(message, error = false) {
  const target = $('#toast');
  const dismiss = () => { target.hidden = true; clearTimeout(toastTimer); };
  target.replaceChildren(el('div', { class: 'toast-row' }, helperIcon(error ? 'exclamationCircle' : 'checkCircle'), el('p', { class: 'toast-message' }, message), el('button', { type: 'button', class: 'toast-close', 'aria-label': '关闭通知', onclick: dismiss }, helperIcon('x'))));
  target.className = `toast ${error ? 'toast-error' : 'toast-success'}`; target.hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(dismiss, error ? 6500 : 3500);
}
async function copyText(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch (_) { /* An embedded console may lack clipboard permission. */ }
  const area = el('textarea', { class: 'sr-only', readonly: true, tabindex: '-1', value: text });
  const previous = document.activeElement;
  document.body.append(area);
  try { area.select(); return document.execCommand('copy'); } catch (_) { return false; }
  finally { area.remove(); previous?.focus({ preventScroll: true }); }
}
async function api(path, method = 'GET', body, options = {}) {
  const headers = {};
  if (!isNativeConsole) headers['X-Helper-UI'] = '1';
  if (token) headers.Authorization = `Bearer ${token}`;
  const fileUpload = body instanceof Blob;
  if (body !== undefined) headers['Content-Type'] = fileUpload ? 'application/octet-stream' : 'application/json';
  Object.assign(headers, options.headers);
  const session = token;
  const response = await fetch(`${ADMIN_API}${path}`, {
    method,
    credentials: isNativeConsole ? 'omit' : 'same-origin',
    redirect: 'error',
    signal: options.signal || (method === 'GET' ? pageAbort?.signal : undefined),
    headers,
    ...(body !== undefined ? { body: fileUpload ? body : JSON.stringify(body) } : {})
  });
  let data; try { data = await response.json(); } catch (_) { data = null; }
  if (!response.ok) {
    // A slow request from a session that has since been replaced must not sign out the new one.
    if (response.status === 401 && session === token) {
      token = '';
      saveSession('');
      authorized = false;
      sessionChecked = true;
      $('#connection-key').value = '';
      $('#connection-feedback').textContent = '请重新验证管理员身份。';
      $('#connection-feedback').className = 'connection-feedback warning';
      // Background panels can fail after a sibling already exposed admin data.
      ++generation;
      cleanupPage();
      editor.close();
      disconnected();
    }
    const detail = data?.detail || data?.message || `请求失败 (${response.status})`;
    let message = typeof detail === 'string' ? detail : JSON.stringify(detail);
    const retry = response.headers.get('Retry-After');
    if (retry && path.startsWith('/automations/') && !/\d+\s*(秒|分钟)/.test(message)) {
      const seconds = /^\d+$/.test(retry) ? Number(retry) : Math.ceil((Date.parse(retry) - Date.now()) / 1000);
      if (Number.isSafeInteger(seconds) && seconds > 0) message += `（${seconds} 秒后可重试）`;
    }
    throw Object.assign(new Error(message), { status: response.status });
  }
  return options.etag ? { data, etag: response.headers.get('etag') } : data;
}
async function run(action, message, reload = true) {
  const version = generation;
  try { await action(); if (version !== generation) return; if (message) toast(message); if (reload) await reloadSection(reload); }
  catch (error) { toast(errorText(error), true); }
}
function card(title, subtitle, content, action) { return el('section', { class: 'card' }, title ? el('div', { class: 'card-header' }, el('div', {}, el('h2', {}, title), subtitle ? el('p', {}, subtitle) : null), action) : null, content); }
function table(headers, rows) {
  return el('div', { class: 'table-wrap' }, el('table', { class: 'table' }, el('thead', {}, el('tr', {}, headers.map(h => el('th', {}, h)))), el('tbody', {}, rows)));
}
function row(cells) { return el('tr', {}, cells.map(cell => el('td', {}, cell))); }
function nameCell(name, secondary) { return el('div', {}, el('span', { class: 'name' }, name || '—'), secondary ? el('span', { class: 'secondary' }, secondary) : null); }
function switcher(checked, action, label = '', isDisabled = () => false) {
  const caption = el('span', {}, label);
  const values = ['已启用', '已暂停'].includes(label) ? ['已暂停', '已启用'] : ['开启', '关闭'].includes(label) ? ['关闭', '开启'] : label === '启用' ? ['启用', '已启用'] : null;
  const input = el('input', { type: 'checkbox', class: 'helper-switch-input', checked, 'aria-label': label || '启用', onchange: async event => {
    input.disabled = true;
    try { await action(event.target.checked); if (values) { caption.textContent = values[Number(input.checked)]; input.setAttribute('aria-label', caption.textContent); } }
    catch (error) { input.checked = !input.checked; toast(errorText(error), true); }
    finally { input.disabled = isDisabled(); }
  } });
  return el('label', { class: 'helper-switch' }, input, el('span', { class: 'switch', 'aria-hidden': 'true' }, el('span', { class: 'switch-thumb' })), caption);
}
function field(label, input, help) { return el('label', { class: 'field' }, el('span', {}, label), input, help ? el('small', {}, help) : null); }
function input(name, value = '', type = 'text', extra = {}) { return el('input', { name, value, type, ...extra }); }
function textArea(name, value = '', extra = {}) { return el('textarea', { name, rows: 4, value, ...extra }); }
function modal(title, content, save, submitText = '保存', reload = true) {
  const version = generation;
  const form = el('form'); const feedback = el('div', { class: 'form-error', role: 'alert' });
  const submit = el('button', { class: 'button primary', type: 'submit' }, submitText);
  form.append(el('div', { class: 'dialog-header' }, el('h2', {}, title), button('✕', () => editor.close(), 'ghost', { 'aria-label': '关闭' })), el('div', { class: 'dialog-body' }, content, feedback), el('div', { class: 'dialog-footer' }, button('取消', () => editor.close()), submit));
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (submit.disabled) return;
    feedback.textContent = ''; submit.disabled = true;
    try {
      await save(form);
      // A slow send can finish after the operator closed it and opened a different editor.
      if (editor.contains(form)) editor.close();
      if (reload && version === generation) await reloadSection(reload);
    } catch (error) { feedback.textContent = errorText(error); } finally { submit.disabled = false; }
  });
  editor.replaceChildren(form); editor.showModal();
  return submit;
}
function setConnectionState(connected) {
  const summary = $('#connection-summary');
  const form = $('#connection-form');
  const badge = $('#connection-badge');
  const urlInput = $('#connection-url');
  const keyInput = $('#connection-key');
  const connectBtn = $('#connect');
  const toggleBtn = $('#toggle-connection-form');
  const system = resolveRoute(activePage.slice(1)).page === 'system';
  // The same form handles initial binding, reauthentication and explicit replacement.
  // Never show it while checking a cookie or while rendering an unrelated page.
  $('.connection-card').hidden = isNativeConsole || !sessionChecked || (connected && !system);
  summary.hidden = !connected;
  form.hidden = connected && !showCredentialForm;
  toggleBtn.textContent = showCredentialForm ? '取消更换' : '更换 Key';
  toggleBtn.setAttribute('aria-expanded', String(showCredentialForm));
  urlInput.readOnly = connected || configured;
  badge.className = connected ? 'pill green' : configured ? 'pill amber' : 'pill';
  badge.textContent = connected ? '已连接' : configured ? '已绑定 · 待验证' : '未连接';
  $('#connection-title').textContent = connected ? '管理连接' : configured ? '验证管理员身份' : '连接 sub2api';
  $('#connection-description').textContent = connected ? '退出只结束当前浏览器会话，后台任务会继续运行。'
    : configured ? '服务已绑定，请输入管理员 API Key 继续。' : '填写服务地址和管理员 API Key 完成绑定。';
  connectBtn.textContent = connected ? '更新管理员 Key' : configured ? '验证管理员身份' : '连接服务';
  keyInput.placeholder = connected ? '输入新的管理员 API Key' : '输入 sub2api 管理员 API Key';
}
function disconnected() {
  showCredentialForm = false;
  main.removeAttribute('aria-label');
  main.replaceChildren();
  if (isNativeConsole) main.append(notice('管理员会话已失效，请重新打开助手。', 'warning'));
  setConnectionState(false);
}
async function initializeConnection() {
  const feedback = $('#connection-feedback');
  try {
    const response = await fetch(`${ADMIN_API}/connection`, { credentials: isNativeConsole ? 'omit' : 'same-origin', redirect: 'error' });
    const info = await response.json();
    if (!response.ok) throw new Error(typeof info.detail === 'string' ? info.detail : '连接信息加载失败');
    configured = Boolean(info.configured);
    $('#connection-url').value = info.upstream_url || sourceHostHint;
  } catch (error) {
    $('#connection-url').value = sourceHostHint;
    feedback.textContent = `连接信息暂时无法读取：${errorText(error)}。可以在上方手动填写服务地址。`;
    feedback.className = 'connection-feedback error';
  }
  if (!isNativeConsole && !token && !configured) sessionChecked = true;
  await render();
}
$('#connection-form').addEventListener('submit', async event => {
  event.preventDefault(); const submit = $('#connect'); const feedback = $('#connection-feedback');
  submit.disabled = $('#toggle-connection-form').disabled = $('#disconnect-summary').disabled = true;
  feedback.textContent = '正在验证管理员 Key…'; feedback.className = 'connection-feedback';
  try {
    const response = await fetch(`${ADMIN_API}/connection`, {
      method: 'POST',
      credentials: isNativeConsole ? 'omit' : 'same-origin',
      redirect: 'error',
      headers: { 'Content-Type': 'application/json', ...(!isNativeConsole ? { 'X-Helper-UI': '1' } : {}) },
      body: JSON.stringify({ url: $('#connection-url').value.trim(), admin_key: $('#connection-key').value.trim(), helper_url: location.origin })
    });
    const data = await response.json();
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail || `连接失败 (${response.status})`));
    if (!data.session) throw new Error('服务未返回有效会话，请重试。');
    token = data.session; saveSession(token); configured = true; authorized = true; sessionChecked = true; showCredentialForm = false;
    $('#connection-key').value = '';
    if (data.upstream_url) $('#connection-url').value = data.upstream_url;
    feedback.textContent = data.warning || '';
    feedback.className = 'connection-feedback warning';
    if (!data.warning || resolveRoute(activePage.slice(1)).page !== 'system') toast(data.warning || '管理员身份已验证，Key 已加密保存。', Boolean(data.warning));
    await render();
  } catch (error) { feedback.textContent = errorText(error); feedback.className = 'connection-feedback error'; }
  finally { submit.disabled = $('#toggle-connection-form').disabled = $('#disconnect-summary').disabled = false; }
});
$('#toggle-connection-form')?.addEventListener('click', () => {
  showCredentialForm = !showCredentialForm;
  if (!showCredentialForm) {
    $('#connection-key').value = '';
    $('#connection-feedback').textContent = '';
  }
  setConnectionState(authorized);
  if (showCredentialForm) $('#connection-key')?.focus();
});
async function accountsPage() {
  state.accounts = await api('/accounts');
  const tbody = el('div');
  function paint(query = '') {
    const entries = state.accounts.filter(a => `${a.name} ${a.id} ${a.platform}`.toLowerCase().includes(query.toLowerCase()));
    tbody.replaceChildren(entries.length ? table(['账号', '平台', '状态', '参与调度', '分组'], entries.map(a => row([
      nameCell(a.name, `ID ${a.id}`), helperPlatformBadge(a.platform) || '—', pill(a.status || '—', a.status === 'active' ? 'green' : 'red'),
      switcher(a.schedulable, async value => {
        if (!confirm(`确认${value ? '开启' : '关闭'}「${a.name}」的调度？如果由定时规则管理，请先停用规则。`)) throw new Error('已取消操作');
        await api(`/accounts/${a.id}/schedulable`, 'POST', { schedulable: value }); a.schedulable = value; toast('调度状态已更新');
      }, a.schedulable ? '开启' : '关闭'), (a.group_ids || []).join(', ') || '—'
    ]))) : empty('没有匹配的账号'));
  }
  paint();
  const search = input('search', '', 'search', { placeholder: '搜索账号名称、ID 或平台', oninput: e => paint(e.target.value) });
  return [card('', '', [el('div', { class: 'toolbar' }, el('div', { class: 'search' }, search), el('span', { class: 'count' }, `共 ${state.accounts.length} 个账号`)), tbody])];
}
async function editSchedule(item = {}) {
  try { state.accounts = await api('/accounts'); } catch (error) { toast(errorText(error), true); return; }
  const defaultZone = state.status.timezone || 'Asia/Shanghai';
  const startInput = input('start', item.start || '23:00', 'time', { required: true });
  const endInput = input('end', item.end || '09:00', 'time', { required: true });
  const nameInput = input('name', item.name || '', 'text', { maxlength: 100, placeholder: '留空将按所选账号与时段自动生成' });
  const zoneInput = input('timezone', item.timezone || defaultZone, 'text', { required: true });
  const weekdays = el('div', { class: 'checklist' }, dayNames.map((name, i) => el('label', { class: 'check-chip' }, input('weekdays', String(i), 'checkbox', { checked: (item.weekdays || [0, 1, 2, 3, 4, 5, 6]).includes(i) }), name)));
  const knownIds = new Set(state.accounts.map(a => a.id));
  const missingAccounts = (item.account_ids || [])
    .filter(id => !knownIds.has(id))
    .map(id => ({ id, name: `原关联账号 #${id}`, platform: '当前列表未返回' }));
  const selectableAccounts = [...state.accounts, ...missingAccounts];
  const picker = el('div', { class: 'account-picker' }, selectableAccounts.length ? selectableAccounts.map(a => el('label', {}, input('account_ids', String(a.id), 'checkbox', { checked: (item.account_ids || []).includes(a.id) }), `${a.name} · #${a.id} · ${a.platform || ''}`)) : el('span', { class: 'muted tiny' }, '上游暂无账号'));
  const summary = el('p', { class: 'schedule-summary', 'data-schedule-summary': 'true', role: 'status' });
  function updateSummary() {
    const selectedIds = [...picker.querySelectorAll('input:checked')].map(node => Number(node.value));
    const selectedAccounts = selectableAccounts.filter(a => selectedIds.includes(a.id));
    const accountText = !selectedAccounts.length ? '所选账号' : selectedAccounts.length === 1 ? selectedAccounts[0].name : `${selectedAccounts[0].name} 等 ${selectedAccounts.length} 个账号`;
    const selectedDays = [...weekdays.querySelectorAll('input:checked')].map(node => Number(node.value));
    const dayText = selectedDays.length === 7 ? '每天' : selectedDays.length ? selectedDays.map(n => dayNames[n]).join('、') : '未选择星期';
    const startVal = startInput.value || '23:00', endVal = endInput.value || '09:00';
    const overnight = endVal < startVal;
    const tz = zoneInput.value.trim() || defaultZone;
    summary.textContent = `${accountText} ${dayText} ${startVal} 开启、${overnight ? '次日 ' : ''}${endVal} 关闭（${tz}）`;
  }
  picker.addEventListener('change', updateSummary);
  weekdays.addEventListener('change', updateSummary);
  startInput.addEventListener('input', updateSummary);
  endInput.addEventListener('input', updateSummary);
  zoneInput.addEventListener('input', updateSummary);
  updateSummary();
  const moreSettings = el('details', { class: 'more-settings' },
    el('summary', {}, '更多设置'),
    el('div', { class: 'more-settings-body' },
      field('规则名称', nameInput),
      field('执行日期', weekdays, '日期按开启时间所属日计算。周一 23:00 开启，周二 09:00 关闭。'),
      field('自定义时区', zoneInput)));
  modal(item.id ? '编辑定时调度' : '新建定时调度', [
    field('管理账号', picker),
    el('div', { class: 'field-row' }, field('开启时间', startInput), field('关闭时间', endInput)),
    summary,
    moreSettings,
    el('label', { class: 'check-row' }, input('enabled', 'yes', 'checkbox', { checked: item.enabled ?? true }), '启用此规则'),
  ], async form => {
    const data = new FormData(form); const ids = data.getAll('account_ids').map(Number); const days = data.getAll('weekdays').map(Number);
    if (!ids.length) throw new Error('请至少选择一个账号。'); if (!days.length) throw new Error('请至少选择一天。');
    const start = data.get('start'), end = data.get('end');
    const timezone = String(data.get('timezone') || '').trim() || item.timezone || defaultZone;
    const firstAccount = selectableAccounts.find(a => a.id === ids[0]);
    const defaultName = ids.length === 1 && firstAccount
      ? autoRuleName(firstAccount.name, ` ${start}-${end}`)
      : autoRuleName(`定时调度 (${ids.length} 个账号)`, ` ${start}-${end}`);
    const name = String(data.get('name') || '').trim() || item.name || defaultName;
    await api(`/schedules${item.id ? `/${item.id}` : ''}`, item.id ? 'PUT' : 'POST', { name, start, end, timezone, account_ids: ids, weekdays: days, enabled: data.has('enabled') }); toast('定时调度已保存');
  }, '保存', 'schedules');
}
function mailNotReady() { return `邮件服务尚未就绪：${state.status.mail_problem_text || '请先到「用户运营 → 邮件服务」确认'}`; }
function mailNotice() {
  if (state.status.mail_configured) return null;
  return el('div', { class: 'notice warning mail-setup' },
    el('div', {}, el('h3', {}, '邮件服务尚未就绪'), el('p', {}, state.status.mail_problem_text || '请先核对 SMTP 设置。')),
    el('a', { href: '#smtp', class: 'button small' }, '去配置'));
}
function sendEmail(user) {
  if (!state.status.mail_configured) { toast(mailNotReady(), true); return; }
  modal(`发送邮件 · ${user.email}`, [field('邮件主题', input('subject', '', 'text', { required: true, maxlength: 200 })), field('邮件正文', textArea('body', '', { required: true, rows: 7 }), '以纯文本邮件发送。')], async form => {
    if (!confirm(`确认向 ${user.email} 发送此邮件？`)) throw new Error('已取消发送。'); const data = new FormData(form);
    await api(`/users/${user.id}/email`, 'POST', { subject: data.get('subject'), body: data.get('body') }); toast('邮件已发送');
  }, '发送邮件');
}
async function reminderTestDialog({ user, rule }) {
  const history = $('#mail-history-card');
  const ruleSelect = el('select', { name: 'rule_id' }, state.rules.map(r => el('option', { value: r.id }, r.name + (r.enabled ? '' : '（已暂停）'))));
  if (rule) ruleSelect.value = String(rule.id);
  const userSelect = rule ? el('select', { name: 'user_id', disabled: true }, el('option', { value: '' }, '选择用户')) : null;
  const preview = el('div', { class: 'inline-preview', 'aria-live': 'polite' });
  let version = 0, current = null;
  const retryPreview = button('重新预览', () => loadPreview(), 'small', { hidden: true });
  const submit = modal('测试提醒', [field('规则', ruleSelect), userSelect ? field('用户', userSelect) : null,
    notice('这是一封真实邮件，只用于检查模板与送达；不会计入自动提醒的发送记录，也不会触发禁用。', 'warning'), preview, retryPreview], async () => {
    if (!current) throw new Error('请先核对邮件预览。');
    const { userId, rule_id, token, recipient } = current;
    if (!confirm(`确认向 ${recipient} 发送这封测试提醒？`)) throw new Error('已取消发送。');
    ruleSelect.disabled = true; if (userSelect) userSelect.disabled = true;
    try { await api(`/users/${userId}/reminder-test`, 'POST', { rule_id, token }); }
    catch (error) { current = null; submit.hidden = true; retryPreview.hidden = false; throw error; }
    finally { ruleSelect.disabled = false; if (userSelect) userSelect.disabled = false; }
    toast(`测试提醒已发送给 ${recipient}`);
    if (history?.isConnected) history.reload();
    if (rule) await api('/reminder-marks').catch(error => toast(`测试提醒已发送给 ${recipient}；标记读取失败：${errorText(error)}`, true));
  }, '发送测试提醒', !rule);
  async function loadPreview() {
    const request = ++version, userId = user?.id || userSelect?.value;
    current = null; submit.hidden = false; submit.disabled = true; retryPreview.hidden = true; $('.form-error', submit.form).textContent = '';
    if (!ruleSelect.value || !userId) { preview.textContent = !ruleSelect.value ? '暂无提醒规则' : '请选择收件用户。'; return; }
    preview.textContent = '正在读取邮件预览…';
    try {
      const data = await api(`/users/${userId}/reminder-preview?rule_id=${encodeURIComponent(ruleSelect.value)}`);
      if (request !== version) return;
      preview.replaceChildren(el('div', { class: 'inline-preview-head' }, el('strong', {}, data.subject)),
        el('p', { class: 'caption mb-2' }, `收件人：${data.recipient || '无邮箱'}`), el('div', { class: 'template-preview' }, data.body));
      if (!data.idle) preview.append(notice('该用户目前未达到闲置条件。'));
      if (data.rule_enabled) preview.append(notice('该规则启用中，之后仍会按计划自动提醒。'));
      current = { userId, ...data }; submit.disabled = !data.recipient || !data.token;
    } catch (error) {
      if (request === version) { preview.replaceChildren(notice(errorText(error), 'error')); retryPreview.hidden = false; }
    }
  }
  ruleSelect.addEventListener('change', loadPreview); userSelect?.addEventListener('change', loadPreview);
  loadPreview();
  if (userSelect) {
    try {
      const users = await api('/users');
      userSelect.append(...users.map(u => el('option', { value: u.id, disabled: !u.email }, `${u.email || '无邮箱'} · #${u.id}`)));
      userSelect.disabled = false;
    } catch (error) { preview.replaceChildren(notice(`用户读取失败：${errorText(error)}`, 'error')); }
  }
}
function indexMailSummaries(value) {
  const map = {};
  if (!value || typeof value !== 'object') return map;
  const list = Array.isArray(value) ? value : Array.isArray(value.items) ? value.items : null;
  if (list) {
    for (const item of list) if (item && item.user_id != null) map[item.user_id] = item;
    return map;
  }
  const obj = value.summaries && typeof value.summaries === 'object' ? value.summaries
    : value.users && typeof value.users === 'object' ? value.users
    : value;
  for (const [id, item] of Object.entries(obj)) if (item && typeof item === 'object') map[id] = item;
  return map;
}
// Rows, mail marks and the live balance marks come from one combined read: no per-user requests.
// While the list stays visible it is re-read about once a minute (and once when the tab comes back to
// the foreground), so a recharged or otherwise recovered user loses the tint without reopening the page.
const USERS_REFRESH_MS = 60000;
let usersViewStop = null;
function balanceFlagLive(summary) {
  // A balance tint is valid only until the server's own expiry; a failed re-read never extends it.
  // What lies underneath is not guessed here: the next successful read shows it.
  if (!summary || summary.source !== 'balance' || typeof summary.balance_flag_id !== 'string' || !summary.balance_flag_id) return null;
  const until = typeof summary.balance_expires_at === 'string' ? Date.parse(summary.balance_expires_at) : NaN;
  return Number.isFinite(until) && until > Date.now() ? summary.balance_flag_id : null;
}
async function usersPage() {
  const version = generation;
  const readCombined = () => api('/users?with_marks=true');
  const [usersRes, rules] = await Promise.allSettled([readCombined(), api('/rules')]);
  // A page that finishes after the admin moved on must never register its timers or overwrite state.
  if (version !== generation) throw new Error('页面已切换');
  if (usersRes.status === 'rejected') throw usersRes.reason;
  const initial = usersRes.value;
  if (!Array.isArray(initial?.users) || !initial.summaries || typeof initial.summaries !== 'object' || !initial.marks || typeof initial.marks !== 'object') {
    throw new Error('用户列表读取失败：响应格式不兼容');
  }
  state.users = initial.users; state.rules = rules.status === 'fulfilled' ? rules.value : [];
  let reminded = initial.marks;
  let mailSummaries = indexMailSummaries(initial.summaries);
  const target = el('div');
  const count = el('span', { class: 'count' }, `共 ${state.users.length} 位用户`);
  let query = ''; let active = true;
  function paint() {
    const users = state.users.filter(u => (!active || u.status === 'active') && `${u.email} ${u.username} ${u.id}`.toLowerCase().includes(query.toLowerCase()));
    target.replaceChildren(users.length ? table(['用户', '状态', '角色', '最后模型调用', '注册时间', '操作'], users.map(u => {
      const mark = reminded[u.id];
      const summary = mailSummaries[u.id];
      const isReminded = Boolean(summary?.reminded || mark);
      // The server decides the tint; without a summary (that user has no row state) a known test mark still shows yellow.
      let tone = tones[summary?.tone] ? summary.tone : (!summary && mark ? 'yellow' : null);
      const liveFlag = balanceFlagLive(summary);
      if (tone && summary?.source === 'balance' && !liveFlag) tone = null; // expired while a re-read failed: show nothing rather than a stale tint
      const hasMail = summary ? summary.has_mail !== false : Boolean(mark);
      const toneIsReminder = /^已发(闲置|测试)提醒/.test(summary?.tone_label || '');
      const hasIdle = Boolean(summary?.idle_reminder || summary?.kind === 'idle_reminder');
      const idleAt = summary?.idle_reminder && typeof summary.idle_reminder === 'object' ? summary.idle_reminder.at : summary?.at;
      const hasTest = Boolean(summary?.reminder_test || summary?.kind === 'reminder_test' || mark);
      const testAt = summary?.reminder_test && typeof summary.reminder_test === 'object' ? summary.reminder_test.at
        : (summary?.reminder_test === true || summary?.kind === 'reminder_test') ? summary?.at : mark?.at;
      const hasManual = !isReminded && Boolean(summary?.manual || (summary?.count > 0));
      const manualAt = summary?.manual && typeof summary.manual === 'object' ? summary.manual.at : summary?.at;
      const badges = [];
      if (hasIdle) badges.push(pill(idleAt ? `已发闲置提醒 · ${fmtTime(idleAt)}` : '已发闲置提醒', 'amber'));
      if (hasTest) badges.push(pill(testAt ? `已发测试提醒 · ${fmtTime(testAt)}` : '已发测试提醒', 'amber'));
      if (tone && summary && (summary.source === 'balance' || !toneIsReminder)) {
        const when = summary.source === 'balance' || !summary.tone_at ? '' : ` · ${fmtTime(summary.tone_at)}`;
        badges.push(pill(`${summary.tone_label || '已标记'}${when}`, tonePills[tone]));
      }
      if (!badges.length && hasManual) badges.push(pill(manualAt ? `已发邮件 · ${fmtTime(manualAt)}` : '已发邮件'));
      return el('tr', { ...(tone ? { 'data-tone': tone } : {}) },
        el('td', {}, nameCell(u.email, u.username ? `${u.username} · #${u.id}` : `#${u.id}`), badges.length ? el('div', { class: 'user-marks' }, ...badges) : null),
        el('td', {}, pill(u.status, u.status === 'active' ? 'green' : 'red')), el('td', {}, pill(u.role || 'user')),
        el('td', {}, fmtTime(u.last_used_at)), el('td', {}, fmtTime(u.created_at)),
        el('td', {}, el('div', { class: 'button-group' }, button('✉ 发邮件', () => sendEmail(u), 'small', { disabled: !state.status.mail_configured }),
          button('测试提醒', () => reminderTestDialog({ user: u }), 'small', { disabled: !u.email || !state.rules.length }),
          hasMail && (isReminded || hasManual || summary?.tone) ? button('清除标记', () => {
            if (confirm(`确认清除 ${u.email} 的邮件标记？发信记录与防重复发信的台账保留，之后再发信会重新标记；若仍有余额标记等其他标色，行会保留对应颜色。`)) run(() => api(`/users/${u.id}/mail-marks/clear`, 'POST'), '邮件标记已清除');
          }, 'small') : null,
          // Offered by the mark's source, not its colour: a balance-only row has no mail to clear, and
          // the mail clear above never touches the balance episode. The id is read at click time so a
          // background refresh can never make the button quote an episode the server already dropped.
          liveFlag ? button('清除余额标记', () => {
            if (!confirm(`确认清除 ${u.email} 的这次余额标记？不改余额；条件解除后再次跌破或新的一天会重新标记。`)) return;
            run(async () => {
              try {
                const flag = balanceFlagLive(mailSummaries[u.id]);
                if (!flag) throw new Error('余额标记已变化或已解除，请刷新后重试。');
                await api(`/users/${u.id}/balance-flag/dismiss`, 'POST', { balance_flag_id: flag });
                // A confirmed dismissal stands even if the follow-up listing is unavailable.
                // Only the server can say which mail tint, if any, should reappear.
                const current = mailSummaries[u.id];
                if (version === generation && current?.balance_flag_id === flag) {
                  mailSummaries[u.id] = { ...current, tone: null, source: '', tone_label: '', balance_flag_id: null, balance_expires_at: null };
                  paint(); armExpiry();
                }
              } finally {
                // Whatever the server answered, the row is re-read at once: a success drops the tint,
                // a refusal adopts the episode the server holds now so the retry quotes the right id.
                await refreshNow(true);
              }
            }, '余额标记已清除', false);
          }, 'small') : null,
          button(u.status === 'active' ? '禁用' : '启用', () => {
            const status = u.status === 'active' ? 'disabled' : 'active'; if (confirm(`确认${status === 'active' ? '启用' : '禁用'}用户 ${u.email}？`)) run(() => api(`/users/${u.id}/status`, 'POST', { status }), '用户状态已更新');
          }, `small ${u.status === 'active' ? 'danger' : ''}`, { disabled: u.role === 'admin' }))));
    })) : empty('没有匹配的用户'));
  }
  const refreshState = { seq: 0, busy: false, disposed: false, timer: 0, expiryTimer: 0 };
  function armExpiry() {
    clearTimeout(refreshState.expiryTimer); refreshState.expiryTimer = 0;
    let next = 0;
    for (const item of Object.values(mailSummaries)) {
      if (!balanceFlagLive(item)) continue;
      const at = Date.parse(item.balance_expires_at);
      if (!next || at < next) next = at;
    }
    if (!next) return;
    // The server's own deadline is enforced locally too: past it the tint goes with the next repaint,
    // even while every re-read is failing. What replaces it is never guessed.
    refreshState.expiryTimer = setTimeout(() => {
      if (refreshState.disposed || version !== generation) return;
      paint();
      armExpiry();
    }, Math.min(Math.max(next - Date.now(), 0) + 100, 2147483000));
  }
  async function refreshNow(force = false) {
    if (refreshState.disposed || version !== generation || !authorized) return;
    if (refreshState.busy && !force) return;
    refreshState.busy = true;
    const seq = ++refreshState.seq;
    try {
      const data = await readCombined();
      if (refreshState.disposed || version !== generation || !authorized || seq !== refreshState.seq) return;
      if (!Array.isArray(data?.users) || !data.summaries || typeof data.summaries !== 'object' || !data.marks || typeof data.marks !== 'object') return;
      state.users = data.users;
      reminded = data.marks;
      mailSummaries = indexMailSummaries(data.summaries);
      count.textContent = `共 ${state.users.length} 位用户`;
      paint();
      armExpiry();
    } catch (_) {
      // A failed re-read changes nothing shown: the last confirmed state stays, and a balance tint
      // still ends at its own server-given expiry, never later.
    } finally { if (seq === refreshState.seq) refreshState.busy = false; }
  }
  function dispose() {
    if (refreshState.disposed) return;
    refreshState.disposed = true;
    clearInterval(refreshState.timer);
    clearTimeout(refreshState.expiryTimer);
    document.removeEventListener('visibilitychange', onVisible);
    if (usersViewStop === dispose) usersViewStop = null;
  }
  function onVisible() { if (!document.hidden) refreshNow(); }
  document.addEventListener('visibilitychange', onVisible);
  refreshState.timer = setInterval(() => {
    if (refreshState.disposed || version !== generation || !target.isConnected) { dispose(); return; }
    if (!document.hidden) refreshNow();
  }, USERS_REFRESH_MS);
  usersViewStop = dispose;
  const search = input('search', '', 'search', { placeholder: '搜索邮箱、用户名或 ID', oninput: e => { query = e.target.value; paint(); } });
  paint();
  armExpiry();
  return [mailNotice(), rules.status === 'rejected' ? notice(`闲置提醒读取失败：${errorText(rules.reason)}`, 'error') : null,
    card('', '', [el('div', { class: 'toolbar' }, el('div', { class: 'search' }, search), switcher(true, async value => { active = value; paint(); }, '仅启用用户'), count), target])];
}
function editEmailTemplate(item = {}) {
  modal(item.id ? '编辑邮件模板' : '新建邮件模板', [
    field('模板名称', input('name', item.name || '', 'text', { required: true, maxlength: 80, placeholder: '例如 额度续费提醒' })),
    field('默认邮件主题', input('subject', item.subject || '', 'text', { required: true, maxlength: 200, placeholder: '例如 账户提醒通知' })),
    field('默认邮件正文', textArea('body', item.body || '', { required: true, rows: 6, maxlength: 5000, placeholder: '您好 {username}，...' }), '支持模板变量：{username}、{email}、{last_used_at}、{balance}（钱包余额，USD，不含订阅额度）。'),
    field('标注颜色', toneSelect('color', item.color || 'gray'), '用此模板发信后，用户列表中该用户的行会标成这个颜色，默认灰色。自定义邮件内容不标色。')
  ], async form => {
    const data = new FormData(form);
    const payload = { name: String(data.get('name') || '').trim(), subject: String(data.get('subject') || '').trim(), body: String(data.get('body') || '').trim(), color: String(data.get('color') || 'gray') };
    await api(`/email-templates${item.id ? `/${item.id}` : ''}`, item.id ? 'PUT' : 'POST', payload);
    toast('邮件模板已保存');
  }, '保存', 'rules');
}
function editRule(item = {}) {
  const moreSettings = el('details', { class: 'more-settings' },
    el('summary', {}, '更多设置'),
    el('div', { class: 'more-settings-body' },
      field('规则名称', input('name', item.name || '', 'text', { maxlength: 100, placeholder: '留空将按闲置天数自动生成' }))));
  modal(item.id ? '编辑自动化规则' : '新建自动化规则', [
    field('连续未使用天数', input('days', item.days || 30, 'number', { required: true, min: 1, max: 3650 }), '按最后模型调用时间判断，管理员不参与。'),
    field('提醒邮件主题', input('subject', item.subject || '账户长期未使用提醒', 'text', { required: true, maxlength: 200 })),
    field('提醒邮件正文', textArea('body', item.body || '您好，您的账户已超过 {days} 天未使用，请及时登录查看。如有疑问请联系管理员。', { required: true, rows: 5 }), '支持模板变量：{email}、{username}、{days}、{last_used_at}、{balance}（钱包余额，USD，不含订阅额度）。'),
    el('div', { class: 'field' }, el('label', { class: 'check-row' }, input('disable_after_email', 'yes', 'checkbox', { checked: item.disable_after_email ?? false }), '提醒邮件发送成功后禁用用户')),
    moreSettings,
    el('label', { class: 'check-row' }, input('enabled', 'yes', 'checkbox', { checked: item.enabled ?? false }), '启用此规则'),
  ], async form => {
    const data = new FormData(form); const enabled = data.has('enabled'), days = Number(data.get('days'));
    const name = String(data.get('name') || '').trim() || item.name || `闲置 ${days} 天提醒`;
    if (enabled && !confirm('启用此规则后，符合条件的用户可能在下次检查时被发信或禁用。确认保存？')) throw new Error('已取消保存。');
    await api(`/rules${item.id ? `/${item.id}` : ''}`, item.id ? 'PUT' : 'POST', { name, days, subject: data.get('subject'), body: data.get('body'), disable_after_email: data.has('disable_after_email'), enabled }); toast('自动化规则已保存');
  }, '保存', 'automations');
}
const automationTypes = { monthly_rewards: '月度用量排名奖励', balance_below_usage: '余额低于今日消耗标色' };
function automationPayload(item, enabled = item.enabled) {
  if (item.type === 'balance_below_usage') return { name: item.name, type: item.type, timezone: item.timezone, enabled, color: item.color || 'green' };
  return { name: item.name, type: 'monthly_rewards', timezone: item.timezone, enabled, mode: item.mode,
    economical_enabled: item.economical_enabled === true, rewards: item.rewards.map(tier => ({ rank: tier.rank, amount: tier.amount })) };
}
async function editAutomation(item = {}) {
  const defaultZone = state.status.timezone || 'Asia/Shanghai';
  const type = el('select', { name: 'type' }, Object.entries(automationTypes).map(([key, title]) => el('option', { value: key, ...((item.type || 'monthly_rewards') === key ? { selected: true } : {}) }, title)));
  if (item.id) type.disabled = true;
  const details = el('div');
  function paintBalance() {
    const nameInput = input('name', item.name || '', 'text', { maxlength: 100, placeholder: '默认：余额低于今日消耗标色' });
    details.replaceChildren(
      notice('原站用户列表的今日总消耗（含订阅）大于钱包余额时，整行标色。只用订阅的用户也计入，金额相等时不标色。时区跟随原站。仅统计启用中的普通用户，不发邮件、不改余额、不改用户状态。约每 5 分钟更新消耗，列表约每 60 秒复核余额。充值后余额达到今日总消耗，通常一分钟内恢复，无需重开页面。'),
      field('标注颜色', toneSelect('color', item.color || 'green'), '默认绿色。同一用户同时有此标色和邮件标色时，显示此标色。'),
      el('details', { class: 'more-settings' }, el('summary', {}, '更多设置'),
        el('div', { class: 'more-settings-body' }, field('规则名称', nameInput))));
  }
  function paint() { (type.value === 'balance_below_usage' ? paintBalance : paintMonthly)(); }
  function paintMonthly() {
    const nameInput = input('name', item.name || '', 'text', { maxlength: 100, placeholder: '默认：月度用量排名奖励' });
    const zoneInput = input('timezone', item.timezone || defaultZone, 'text', { required: true });
    const mode = el('select', { name: 'mode' }, [['approval', '管理员预览后手动结算'], ['automatic', '每月 1 日自动结算']].map(([value, label]) => el('option', { value, ...((item.mode || 'automatic') === value ? { selected: true } : {}) }, label)));
    const economical = input('economical_enabled', 'yes', 'checkbox', { checked: !item.id || item.economical_enabled === true });
    const tiers = el('div', { class: 'reward-tiers-row' });
    for (const rank of [1, 2, 3]) {
      const tier = (item.rewards || []).find(value => value.rank === rank) || { rank, amount: 0 };
      tiers.append(el('div', { class: 'reward-tier-item' }, input('reward_rank', rank, 'hidden'), field(`第 ${rank} 名奖励（USD）`, input('reward_amount', tier.amount, 'number', { required: true, min: 0, max: 1000000, step: .000001 }))));
    }
    const previewContent = el('div', { class: 'inline-preview-body' },
      null);
    let previewDirty = false;
    const loadInlinePreview = async () => {
      if (!previewButton || previewButton.disabled) return;
      previewButton.disabled = true;
      previewContent.replaceChildren(el('p', { class: 'caption' }, '正在加载已保存规则的执行预览…'));
      try {
        const preview = await api(`/automations/${item.id}/preview`, 'POST');
        if (previewDirty) return;
        const actions = Array.isArray(preview.actions) ? preview.actions : [];
        const period = preview.period || preview.month;
        previewContent.replaceChildren(
          period ? el('p', { class: 'caption' }, `结算周期：${typeof period === 'object' ? JSON.stringify(period) : period}（按已保存规则计算）`) : null,
          previewTable(actions));
      } catch (error) {
        if (!previewDirty) previewContent.replaceChildren(el('p', { class: 'form-error' }, errorText(error)));
      } finally { previewButton.disabled = previewDirty; }
    };
    const previewButton = item.id ? button('加载预览', loadInlinePreview, 'small') : null;
    const invalidateInlinePreview = () => {
      if (!item.id) return;
      previewDirty = true;
      if (previewButton) previewButton.disabled = true;
      previewContent.replaceChildren(el('p', { class: 'caption', 'data-preview-stale': 'true' }, '规则参数已修改，请保存后重新预览。'));
    };
    tiers.addEventListener('input', invalidateInlinePreview);
    tiers.addEventListener('change', invalidateInlinePreview);
    mode.addEventListener('change', invalidateInlinePreview);
    economical.addEventListener('change', invalidateInlinePreview);
    zoneInput.addEventListener('input', invalidateInlinePreview);
    zoneInput.addEventListener('change', invalidateInlinePreview);
    const previewBox = el('div', { class: 'inline-preview', 'data-automation-inline-preview': 'true' },
      el('div', { class: 'inline-preview-head' },
        el('strong', {}, '执行预览'),
        previewButton),
      item.id ? previewContent : null);
    const moreSettings = el('details', { class: 'more-settings' },
      el('summary', {}, '更多设置'),
      el('div', { class: 'more-settings-body' },
        field('规则名称', nameInput),
        field('规则时区', zoneInput)));
    details.replaceChildren(
      tiers,
      el('div', { class: 'field' },
        el('label', { class: 'check-row' }, economical, '启用「\u{1f48e} 最省用户」月度特别奖'),
        el('small', {}, '月用量 ≥ 1B Token 且单价（实际消耗 ÷ 总 Token）最低的活跃用户获奖，奖励额度与第 3 名相同；若与前三名重合，用户领奖时二选一。结算后 7 天内点击领取，逾期失效。')),
      field('执行方式', mode),
      previewBox,
      moreSettings);
  }
  type.addEventListener('change', paint); paint();
  modal(item.id ? '编辑自动化规则' : '新建自动化规则', [field('规则类型', type), details, el('div', { class: 'field mt' }, el('label', { class: 'check-row' }, input('enabled', 'yes', 'checkbox', { checked: item.enabled ?? false }), '启用此规则'))], async form => {
    const data = new FormData(form);
    const timezone = String(data.get('timezone') || '').trim() || item.timezone || defaultZone;
    const rawName = String(data.get('name') || '').trim();
    if (type.value === 'balance_below_usage') {
      const value = { name: rawName || item.name || '余额低于今日消耗标色', type: 'balance_below_usage', timezone, enabled: data.has('enabled'), color: String(data.get('color') || 'green') };
      if (value.enabled && !confirm(`确认启用「${value.name}」？将定期比较钱包余额与原站今日总消耗（含订阅），仅在用户列表里标成${tones[value.color]}，不发邮件、不改余额。`)) throw new Error('已取消保存。');
      await api(`/automations${item.id ? `/${item.id}` : ''}`, item.id ? 'PUT' : 'POST', value); toast('自动化规则已保存');
      return;
    }
    const value = { name: rawName, type: 'monthly_rewards', timezone, enabled: data.has('enabled'), economical_enabled: data.has('economical_enabled') };
    const ranks = data.getAll('reward_rank').map(Number), amounts = data.getAll('reward_amount').map(Number);
    if (!ranks.length) throw new Error('请至少配置一个奖励名次。');
    if (new Set(ranks).size !== ranks.length) throw new Error('奖励名次不能重复。');
    value.name = rawName || item.name || '月度用量排名奖励';
    Object.assign(value, { mode: data.get('mode'), rewards: ranks.map((rank, i) => ({ rank, amount: amounts[i] })) });
    if (value.enabled && !confirm(`确认启用「${value.name}」？${automationScope(value)}，用户须在结算后 7 天内点击领取。`)) throw new Error('已取消保存。');
    await api(`/automations${item.id ? `/${item.id}` : ''}`, item.id ? 'PUT' : 'POST', value); toast('自动化规则已保存');
  }, '保存', 'automations');
}
function automationScope(item) {
  if (item.type === 'balance_below_usage') return '用户列表标色（不发信、不改余额）';
  return item.mode === 'automatic' ? '月初自动结算' : '管理员确认后结算';
}
const automationFieldLabels = {
  id: '对象 ID', user_id: '用户 ID', email: '邮箱', username: '用户', rank: '名次', amount: '奖励（USD）', reward: '奖励（USD）',
  action: '操作', reason: '原因', error: '错误', detail: '详情', period: '结算月份', month: '结算月份', status: '状态',
  actual_cost: '实际费用（USD）', balance: '当前余额（USD）', spent: '今日总消耗（含订阅，USD）',
  award_id: '奖项 ID', award_type: '奖项类型', tokens: '总 Token', unit_price: '单价（USD / 1M Token）', dual_honor: '双冠',
  choice_group: '二选一组别', claim_expires_at: '领取截止时间', claimed_at: '领取时间', expired_at: '过期时间', forfeited_at: '放弃时间'
};
function automationEntries(item) { return Object.entries(item).filter(([key]) => !['ledger_key', 'ownership', 'idempotency_key', 'snapshot', 'rule'].includes(key)); }
function automationValue(key, value) {
  const words = { credit_balance: '结算余额奖励', ready: '待执行', pending: '待核对', needs_review: '待人工核对', done: '已完成', skipped: '已跳过', error: '失败',
    unclaimed: '待领取', forfeited: '已放弃（二选一）', expired: '已过期' };
  if (value === undefined || value === null) return '—';
  if (key === 'award_type') return value === 'economical' ? '\u{1f48e} 最省用户' : value === 'rank' ? '用量排名' : value;
  if (key === 'dual_honor') return value ? '是' : '否';
  if (key.endsWith('_at')) return fmtTime(value);
  return typeof value === 'object' ? JSON.stringify(value) : Object.hasOwn(words, String(value)) ? words[value] : String(value);
}
function previewTable(items) {
  const values = (items || []).map(item => typeof item === 'object' && item !== null ? item : { detail: String(item) });
  if (!values.length) return empty('没有待处理记录');
  const keys = [...new Set(values.flatMap(item => automationEntries(item).map(([key]) => key)))];
  return table(keys.map(key => automationFieldLabels[key] || key), values.map(item => row(keys.map(key => el('span', {}, automationValue(key, item[key]))))));
}
async function previewAutomation(item, trigger) {
  if (trigger.disabled) return;
  trigger.disabled = true;
  try {
    const preview = await api(`/automations/${item.id}/preview`, 'POST');
    if (!trigger.isConnected || editor.open) return; // Never replace a newer editor or its draft.
    const actions = Array.isArray(preview.actions) ? preview.actions : [];
    const skipped = Array.isArray(preview.skipped) ? preview.skipped : [];
    const errors = Array.isArray(preview.errors) ? preview.errors : [];
    const period = preview.period || preview.month;
    const body = el('div', { class: 'dialog-body automation-preview' }, notice(`作用范围：${automationScope(item)}。本次预览 ${actions.length} 个动作，跳过 ${skipped.length} 条${errors.length ? `，另有 ${errors.length} 条检查错误` : ''}。`), preview.frozen ? notice('本月名单和金额已冻结，按原结算记录处理；修改规则不会重复发奖。', 'warning') : null, preview.truncated ? notice('今天有消耗的用户数量已达到上游明细的上限，结果可能不完整。', 'warning') : null, period ? el('p', { class: 'caption' }, `结算周期：${typeof period === 'object' ? JSON.stringify(period) : period}`) : null, el('h3', { class: 'preview-title' }, '拟执行的变更'), previewTable(actions), skipped.length ? [el('h3', { class: 'preview-title' }, '跳过的记录'), previewTable(skipped)] : null, errors.length ? [el('h3', { class: 'preview-title' }, '无法完成检查的记录'), previewTable(errors)] : null);
    const footer = el('div', { class: 'dialog-footer' }, button('关闭', () => editor.close()));
    const runError = el('div', { class: 'form-error', role: 'alert' });
    if (item.enabled && actions.length) footer.append(button('确认执行', async event => {
      const control = event.currentTarget;
      if (control.disabled) return;
      const detail = actions.slice(0, 12).map(a => typeof a === 'object' ? automationEntries(a).map(([k, v]) => `${automationFieldLabels[k] || k}: ${automationValue(k, v)}`).join('，') : String(a)).join('\n');
      if (!confirm(`确认执行「${item.name}」？\n作用范围：${automationScope(item)}\n共 ${actions.length} 个动作：\n${detail}${actions.length > 12 ? '\n其余动作详见预览表。' : ''}\n执行前将重新校验条件。`)) return;
      control.disabled = true;
      runError.remove();
      try {
        const result = await api(`/automations/${item.id}/run`, 'POST');
        toast('执行已完成，请查看结果与执行记录。');
        body.append(el('h3', { class: 'preview-title' }, '执行结果'), notice(`已执行 ${result.executed || 0} 个动作，${(result.errors || []).length} 条错误。`, result.errors?.length ? 'warning' : 'success'), ...(result.actions?.length ? [previewTable(result.actions)] : []), ...(result.errors?.length ? [previewTable(result.errors)] : []));
        control.remove();
      } catch (error) {
        if (editor.open && editor.contains(body)) {
          runError.textContent = errorText(error);
          body.append(runError);
          runError.scrollIntoView({ block: 'nearest' });
        } else if (trigger.isConnected) toast(errorText(error), true);
        control.disabled = false;
      }
    }, 'primary'));
    if (!item.enabled) body.append(notice('此规则尚未启用。可先核对预览内容，启用规则后再执行。', 'warning'));
    editor.replaceChildren(el('div', { class: 'dialog-header' }, el('h2', {}, `规则预览 · ${item.name}`), button('✕', () => editor.close(), 'ghost', { 'aria-label': '关闭' })), body, footer); editor.showModal();
  } catch (error) {
    if (trigger.isConnected) toast(errorText(error), true);
  } finally { trigger.disabled = false; }
}
function settlementContent(settlements, automations, error) {
  const history = settlements.flatMap(settlement => (settlement.actions || []).map(action => ({
    ...action, month: action.month || settlement.month, start_date: settlement.start_date, end_date: settlement.end_date,
    timezone: settlement.timezone, rule_id: settlement.rule_id, settled_at: settlement.settled_at,
    claim_expires_at: action.claim_expires_at || settlement.claim_expires_at
  }))).sort((a, b) => String(b.month).localeCompare(String(a.month)) || (a.rank || 99) - (b.rank || 99));
  const hasUncertain = history.some(action => ['pending', 'needs_review'].includes(action.status));
  const statuses = {
    ready: ['待发放', 'blue'], pending: ['待核对', 'amber'], needs_review: ['待人工核对', 'red'], skipped: ['已跳过', ''],
    unclaimed: ['待领取', 'blue'], done: ['已领取', 'green'], forfeited: ['已放弃（二选一）', ''], expired: ['已过期', 'amber']
  };
  const rows = history.map(action => {
    const status = action.status === 'done' && !action.claim_expires_at ? ['已发放', 'green'] : statuses[action.status] || [action.status || '未知', ''];
    const rule = automations.find(value => String(value.id) === String(action.rule_id));
    const economical = action.award_type === 'economical';
    const award = economical ? '\u{1f48e} 最省用户' : action.rank ? `第 ${action.rank} 名` : '—';
    const unit = economical && action.unit_price != null ? `（单价 $${action.unit_price}/1M）` : '';
    const time = action.status === 'unclaimed' && action.claim_expires_at ? `领取截止 ${fmtTime(action.claim_expires_at)}`
      : fmtTime(action.claimed_at || action.forfeited_at || action.expired_at || action.completed_at || action.attempted_at || action.settled_at);
    return row([nameCell(action.month, `${action.start_date || ''} — ${action.end_date || ''}`),
      `${award}${unit}${action.dual_honor ? ' · 双冠' : ''}`, `#${action.user_id}`, `$${action.amount}`,
      action.actual_cost == null ? '—' : `$${action.actual_cost}`, pill(...status), nameCell(rule?.name || `规则 #${action.rule_id}`, action.timezone),
      time, el('div', { class: 'wrap' }, action.error || action.reason || action.note || '—')]);
  });
  return error ? el('div', { class: 'card-body' }, notice(`结算记录读取失败：${error}`, 'error')) : history.length ? [hasUncertain ? el('div', { class: 'card-body' }, notice('存在待核对的发放记录，这些记录不会自动重试。请先在 sub2api 核查余额变更记录，确认结果后再处理，避免重复奖励。', 'warning')) : null, table(['结算月份', '名次 / 奖项', '用户 ID', '奖励（USD）', '实际费用（USD）', '发放状态', '来源规则 / 时区', '处理时间 / 领取截止', '备注'], rows)] : empty('暂无月度结算记录');
}
// Each card loads on its own: a slow or failed metric never hides the settlement records.
// `refresh` promises only re-paint an already loaded card (e.g. rule names), never gate it.
function lazyCard(version, title, description, busy, load, paint, refresh = [], action) {
  const body = el('div', {}, el('div', { class: 'loading' }, el('span', { class: 'spinner' }), busy));
  const current = () => version === generation && authorized;
  let data;
  const show = () => { const content = paint(data); body.replaceChildren(...(Array.isArray(content) ? content : [content]).filter(node => node != null)); };
  load().then(value => { if (!current()) return; data = value; show(); }).catch(error => { if (version !== generation) return; if (!authorized) { render(); return; } body.replaceChildren(el('div', { class: 'card-body' }, notice(errorText(error), 'error'))); });
  for (const extra of refresh) extra.then(() => { if (data !== undefined && current()) show(); }, () => {});
  return card(title, description, body, action);
}
const costPeriods = { day: '日', month: '月', year: '年' };
const priceFields = { input: '输入', output: '输出', cache_read: '缓存读', cache_write: '缓存写' };
// Settings amounts are decimal strings with at most eight fractional digits. Keep this display-only
// conversion in decimal units too, including annual costs that do not divide evenly by twelve.
const costDecimal = new Intl.NumberFormat('en-US', { useGrouping: false, maximumFractionDigits: 8 });
function monthlyAmount({ amount, period }) {
  const [whole, fraction = ''] = costDecimal.format(amount).split('.');
  const units = BigInt(whole + fraction.padEnd(8, '0'));
  const monthly = period === 'day' ? units * 30n : period === 'year' ? (units + 6n) / 12n : units;
  const digits = monthly.toString().padStart(9, '0');
  return digits.slice(0, -8) + '.' + digits.slice(-8).replace(/0+$/, '').padEnd(2, '0');
}
// The editor read one version of the whole document and replaces it. Sending that version's ETag
// makes the server refuse (412) a write that would silently drop another administrator's change.
async function changePricing(apply) {
  const { data: settings, etag } = await api('/pricing-settings', 'GET', undefined, { etag: true });
  if (apply(settings) === false) return; // A retry confirmed that this exact payment was already saved.
  return api('/pricing-settings', 'PUT', settings, { etag: true, headers: etag ? { 'If-Match': etag } : {} });
}
function costChange(original, index, replacement) {
  return changePricing(({ cost_items }) => {
    const conflict = () => new Error('成本项已变更，请重新打开页面后重试。');
    // Re-reading after a lost response must not append a second payment. Each editor retains its ID.
    if (replacement && cost_items.some(row => row.cost_id === replacement.cost_id && Object.keys(replacement).every(key =>
      key === 'original_amount' ? Number(row[key]) === Number(replacement[key]) : row[key] === replacement[key]))) return false;
    if (!original) {
      if (cost_items.some(row => row.cost_id === replacement.cost_id)) throw conflict();
      cost_items.push(replacement); return;
    }
    // Old rows in pricing-settings have no ID. The operations projection supplies a legacy handle
    // for the same row; check all old fields (the server verifies that handle when converting it).
    const keys = ['name', 'category', 'period', 'amount', 'currency', 'original_amount', 'cny_amount', 'payment_icon', 'payment_method', 'paid_at', 'paid_time', 'entry_id', 'entry_state', 'recurring', 'billing_day', 'billing_month', 'subscription_platform'];
    const matches = row => row && (!row.cost_id && !original.currency || row.cost_id === original.cost_id)
      && keys.every(key => (row[key] ?? '') === (original[key] ?? ''));
    const candidates = cost_items.flatMap((row, i) => matches(row) ? [i] : []);
    const position = candidates.includes(index) ? index : candidates.length === 1 ? candidates[0] : -1;
    if (position < 0) throw conflict();
    cost_items.splice(position, 1, ...(replacement ? [replacement] : []));
  });
}
function paymentMethodField(item) {
  const methods = [{ id: '', label: '' }, ...PAYMENT_METHODS];
  const id = item?.payment_icon || '', label = item?.payment_method || '';
  let selected = methods.findIndex(method => method.id === id && method.label === label);
  // Keep an existing custom label/icon pair verbatim. Do not split a new payment into two controls.
  if (selected < 0) selected = methods.push({ id, label }) - 1;
  const control = el('select', { name: 'payment_method' }, methods.map(method => el('option', { value: method.label },
    method.label || PAYMENT_METHODS.find(preset => preset.id === method.id)?.label || '未选择')));
  const icon = input('payment_icon', id, 'hidden');
  control.selectedIndex = selected;
  control.addEventListener('change', () => { icon.value = methods[control.selectedIndex].id; });
  const widget = field('支付方式', control);
  widget.append(icon);
  return widget;
}
function currencyField(value = 'CNY') {
  const control = el('select', { name: 'currency', required: true },
    el('option', { value: 'CNY' }, '人民币（CNY）'), el('option', { value: 'USD' }, '美元（USD）'));
  control.value = value;
  return field('币种', control);
}
function costPaymentCell(item) {
  const label = item.payment_method || PAYMENT_METHODS.find(method => method.id === item.payment_icon)?.label;
  return label ? el('span', { class: 'inline-flex items-center gap-2' }, paymentIcon(item.payment_icon, 'h-5 w-5'), label) : '—';
}
function paymentAttemptId() { return Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join(''); }
// Only the server's public platform IDs are selectable; never derive one from an account or private note.
function subscriptionPlatformField(category, initial, legacyMissing = false) {
  const select = el('select', { name: 'subscription_platform' });
  const root = field('订阅平台（公开）', select);
  let pending = initial || '', allowMissing = legacyMissing;
  function sync() {
    const visible = category.value === 'subscription';
    root.hidden = !visible; select.disabled = !visible; select.required = visible && !allowMissing;
    if (!visible) select.value = '';
  }
  function changed() {
    allowMissing = false; pending = '';
    sync();
  }
  category.addEventListener('change', changed);
  function populate(platforms = []) {
    const selected = select.value || pending;
    select.replaceChildren(el('option', { value: '' }, allowMissing ? '平台未记录' : '请选择订阅平台'),
      ...platforms.map(p => el('option', { value: p.id }, p.name)));
    select.value = selected; if (!select.value) select.selectedIndex = 0;
    pending = ''; sync();
  }
  sync();
  return { root, sync, changed, populate };
}
function platformValue(data) {
  const id = data.get('subscription_platform');
  return id ? { subscription_platform: id } : {};
}
function costCategoryField(current, initialPlatform, { fixed = false } = {}) {
  const select = el('select', { name: 'category', required: true }, el('option', { value: '' }, '请选择具体分类'));
  const platform = subscriptionPlatformField(select, initialPlatform, !fixed && current === 'subscription' && !initialPlatform);
  const status = el('p', { class: 'caption', role: 'status' });
  const name = input('', '', 'text', { maxlength: 40, autocomplete: 'off' });
  let sequence = 0;
  const manage = el('div', { class: 'button-group' });
  const create = button('创建并选用', async () => {
    const label = name.value.trim();
    if (!label) { status.textContent = '请填写公开分类名称。'; name.focus(); return; }
    create.disabled = true;
    try {
      const created = await api('/operations/categories', 'POST', { name: label });
      await populate(created.id); name.value = ''; details.open = false; select.focus();
    } catch (error) { status.textContent = errorText(error); }
    finally { create.disabled = false; }
  }, 'small');
  const details = el('details', {}, el('summary', {}, '新建公开分类'), field('公开分类名称', name, '分类名可随流水向用户展示。请勿填写账单号、账号等私有信息。'), create);
  const deactivate = button('停用当前分类', async () => {
    const id = select.value, label = select.selectedOptions[0]?.textContent;
    if (!id.startsWith('custom_') || !confirm(`停用公开分类「${label}」？历史记录保留，此分类不再供新成本选择。`)) return;
    deactivate.disabled = true;
    try { await api(`/operations/categories/${encodeURIComponent(id)}`, 'DELETE'); await populate(id); }
    catch (error) { status.textContent = errorText(error); }
    finally { deactivate.disabled = false; }
  }, 'link danger');
  const updateActions = () => { manage.hidden = !(select.value.startsWith('custom_') && select.selectedOptions[0]?.dataset.active === 'true'); };
  select.addEventListener('change', updateActions); manage.append(deactivate); updateActions();
  const retry = button('重新读取分类', () => populate().catch(showError), 'small', { hidden: true });
  function showError(error) { status.textContent = `分类读取失败：${errorText(error)}`; retry.hidden = false; }
  async function populate(selected = current) {
    const request = ++sequence;
    status.textContent = '正在读取分类…'; retry.hidden = true;
    const { items, subscription_platforms } = await api('/operations/categories');
    if (request !== sequence) return;
    const options = items.filter(c => (c.active || c.id === current) && c.id !== 'other_expense');
    select.replaceChildren(el('option', { value: '' }, '请选择具体分类'), ...options.map(c => el('option', { value: c.id, 'data-active': String(c.active) }, c.name + (c.active ? '' : '（已停用）'))));
    select.value = selected || ''; if (!select.value) select.selectedIndex = 0;
    platform.populate(subscription_platforms); updateActions(); status.textContent = '';
  }
  populate().catch(showError);
  if (fixed) select.disabled = true;
  return el('div', {}, field('成本分类', select), platform.root, fixed ? null : [details, manage], status, retry);
}
function editCostItem(item, index, refresh) {
  const costId = item?.cost_id || paymentAttemptId();
  const period = el('select', { name: 'period' }, Object.entries(costPeriods).map(([value, label]) => el('option', { value }, label)));
  period.value = item?.period || 'month';
  const date = input('paid_at', item?.paid_at || '', 'date', { min: '2000-01-01', max: '9998-12-31', required: period.value === 'day' || !!item?.entry_id });
  const time = input('paid_time', item?.paid_time || '', 'time');
  const schedule = costScheduleControl(item, period, date, time);
  modal(item ? '编辑成本项' : '新增成本项', [
    field('名称', input('name', item?.name, 'text', { required: true, maxlength: 100 })),
    el('p', { class: 'caption' }, '入账后，名称会作为备注显示在「站点收支公开」。请勿填写账号或凭证。'),
    item && item.original_amount == null ? notice(`旧记录只有 ${item.amount} 站点额度。请按原始凭证填写币种和金额，不要把额度当作人民币。`) : null,
    el('div', { class: 'field-row' }, currencyField(item?.currency || 'CNY'),
      field('原币金额', input('original_amount', item?.original_amount ?? '', 'number', { required: true, min: '0.01', max: '1000000000', step: '0.01' }))),
    costCategoryField(item?.category, item?.subscription_platform),
    el('div', { class: 'field-row' }, field('周期', period), paymentMethodField(item)),
    el('div', { class: 'field-row items-start' }, field('支付日期', date), field('支付时间（站点时区，选填）', time,
      item?.entry_id || item?.billing_day ? null : '首次入账时留空，自动填入保存时的站点时间。')),
    schedule.root,
    el('p', { class: 'caption' }, '不开启定期记账时，只在填写的支付日期登记一笔。日成本必填日期；月、年成本可留空作预算。折算基准在「站点经营 → 成本与定价」维护。')
  ], async form => {
    const data = new FormData(form);
    const paidTime = date.disabled ? item?.paid_time : data.get('paid_time');
    await costChange(item, index, { cost_id: costId, name: data.get('name').trim(), category: data.get('category'),
      ...platformValue(data), currency: data.get('currency'), original_amount: data.get('original_amount'), period: period.value,
      payment_icon: data.get('payment_icon'), payment_method: data.get('payment_method'), paid_at: schedule.paymentDate(),
      ...(paidTime || item?.paid_time ? { paid_time: paidTime || null } : {}), ...schedule.values() });
    if (refresh) await refresh();
  }, '保存', !refresh);
}
const MODEL_MODALITY_LABELS = { text: '文本', image: '图片', audio: '音频', video: '视频' };
const MODEL_MODALITIES = ['text', 'image', 'audio', 'video'];
const MODEL_EFFORTS = ['minimal', 'low', 'medium', 'high', 'xhigh', 'max'];
const MODEL_INFO_KEYS = ['input', 'output', 'cache_read', 'cache_write', 'context_tokens', 'max_output_tokens', 'input_modalities', 'output_modalities', 'reasoning_efforts', 'supports_reasoning'];
function sameModelInfoValue(a, b) {
  const left = a === undefined ? null : a, right = b === undefined ? null : b;
  if (Array.isArray(left) || Array.isArray(right)) {
    return Array.isArray(left) && Array.isArray(right) && left.length === right.length && left.every((value, index) => value === right[index]);
  }
  return left === right;
}
function sameModelInfo(a, b) {
  return Boolean(a && b) && MODEL_INFO_KEYS.every(key => sameModelInfoValue(a[key], b[key]));
}
function formatTokenCount(n) {
  const value = Number(n);
  if (!Number.isFinite(value) || value <= 0) return '—';
  const trim = num => num.toFixed(1).replace(/\.0$/, '');
  if (value >= 1e9) return `${trim(value / 1e9)}B`;
  if (value >= 1e6) return `${trim(value / 1e6)}M`;
  if (value >= 1e3) return `${trim(value / 1e3)}K`;
  return String(value);
}
function formatModelPrices(info) {
  const pair = entries => entries.filter(([key]) => info[key] !== null && info[key] !== undefined && info[key] !== '').map(([key, label]) => `${label} ${info[key]}`).join(' / ');
  const base = pair([['input', '输入'], ['output', '输出']]);
  const cache = pair([['cache_read', '缓存读'], ['cache_write', '缓存写']]);
  if (!base && !cache) return '—';
  return base && cache ? nameCell(base, cache) : base || cache;
}
function formatTokenLimits(info) {
  if (!info.context_tokens && !info.max_output_tokens) return '—';
  return `${formatTokenCount(info.context_tokens)} / ${formatTokenCount(info.max_output_tokens)}`;
}
function formatModelModalities(info) {
  const fmt = list => Array.isArray(list) && list.length ? list.map(k => MODEL_MODALITY_LABELS[k] || k).join(' ') : '';
  const ins = fmt(info.input_modalities), outs = fmt(info.output_modalities);
  return ins || outs ? `${ins || '—'} → ${outs || '—'}` : '—';
}
function formatModelReasoning(info) {
  if (Array.isArray(info.reasoning_efforts) && info.reasoning_efforts.length) return info.reasoning_efforts.join(' / ');
  if (info.supports_reasoning === true) return '支持思考';
  if (info.supports_reasoning === false) return '不支持思考';
  return '—';
}
function modelPriceChange(original, price, name, replacement) {
  return changePricing(settings => {
    const prices = settings.model_prices;
    if (original !== undefined) {
      if (!Object.hasOwn(prices, original) || !sameModelInfo(prices[original], price)) throw new Error('模型官方信息已变更，请重新打开页面后重试。');
      delete prices[original];
    }
    if (!replacement) return;
    if (Object.keys(prices).some(key => key.trim().toLowerCase() === name.toLowerCase())) throw new Error('该模型已有补录信息，请使用编辑。');
    settings.model_prices = { ...prices, [name]: replacement };
  });
}
async function syncModel(model, getEtag, control, refresh) {
  if (control) control.disabled = true;
  try {
    let etag = getEtag?.();
    if (!etag) etag = (await api('/pricing-settings', 'GET', undefined, { etag: true })).etag;
    const { data: result, etag: nextTag } = await api('/pricing-settings/sync-model', 'POST', { model },
      { etag: true, headers: etag ? { 'If-Match': etag } : {} });
    if (result?.status === 'removed' || result?.status === 'updated') {
      toast(result.status === 'removed' ? `「${model}」官方信息已收录，已切换为官方数据` : `「${model}」已同步官方信息，保留官方缺失项`);
      refresh({ data: result.settings, etag: nextTag });
    } else {
      toast(`官方目录暂未公布「${model}」的补录项，已保留当前补录`);
    }
  } catch (error) {
    toast(errorText(error), true);
  } finally {
    if (control && control.isConnected) control.disabled = false;
  }
}
async function editModelPrice(model, price, afterSave) {
  const adding = model === undefined;
  const modelField = adding ? el('select', { name: 'model', required: true, disabled: true }, el('option', { value: '' }, '选择模型')) : input('model', model, 'text', { readonly: true });
  const status = el('div', { role: 'status', class: 'caption' }, '正在读取模型清单…');
  const modalityChecklist = (name, selected) => {
    const active = new Set(Array.isArray(selected) ? selected : []);
    return el('div', { class: 'checklist' }, MODEL_MODALITIES.map(key =>
      el('label', { class: 'check-chip' }, input(name, key, 'checkbox', { checked: active.has(key) }), MODEL_MODALITY_LABELS[key])));
  };
  const initialMode = price?.supports_reasoning === false ? 'unsupported' : price?.supports_reasoning === true ? 'supported' : '';
  const reasoningMode = el('select', { name: 'reasoning_mode' },
    el('option', { value: '' }, '未填写'),
    el('option', { value: 'supported' }, '支持思考'),
    el('option', { value: 'unsupported' }, '不支持思考'));
  reasoningMode.value = initialMode;
  const activeEfforts = new Set(initialMode === 'unsupported' ? [] : (Array.isArray(price?.reasoning_efforts) ? price.reasoning_efforts : []));
  const effortInputs = [];
  const effortList = el('div', { class: 'checklist' }, MODEL_EFFORTS.map(level => {
    const box = input('reasoning_efforts', level, 'checkbox', { checked: activeEfforts.has(level), disabled: initialMode === 'unsupported' });
    effortInputs.push(box);
    return el('label', { class: 'check-chip' }, box, level);
  }));
  reasoningMode.addEventListener('change', () => {
    const unsupported = reasoningMode.value === 'unsupported';
    for (const box of effortInputs) {
      if (unsupported) box.checked = false;
      box.disabled = unsupported;
    }
  });
  effortList.addEventListener('change', event => {
    if (event.target?.checked && reasoningMode.value !== 'supported') reasoningMode.value = 'supported';
  });
  const submit = modal(adding ? '补录模型信息' : '编辑模型信息', [
    field('模型', modelField), adding ? status : null,
    el('div', { class: 'field-row' },
      field('输入 ($ / 1M)', input('input', price?.input ?? '', 'number', { min: 0, step: 'any', placeholder: '未知' })),
      field('输出 ($ / 1M)', input('output', price?.output ?? '', 'number', { min: 0, step: 'any', placeholder: '未知' }))),
    el('div', { class: 'field-row' },
      field('缓存读 ($ / 1M)', input('cache_read', price?.cache_read ?? '', 'number', { min: 0, step: 'any', placeholder: '未知' })),
      field('缓存写 ($ / 1M)', input('cache_write', price?.cache_write ?? '', 'number', { min: 0, step: 'any', placeholder: '未知' }))),
    el('div', { class: 'field-row' },
      field('上下文大小 (Token)', input('context_tokens', price?.context_tokens ?? '', 'number', { min: 1, max: 100000000, step: 1, placeholder: '如 200000' })),
      field('最大输出 (Token)', input('max_output_tokens', price?.max_output_tokens ?? '', 'number', { min: 1, max: 100000000, step: 1, placeholder: '如 64000' }))),
    el('div', { class: 'field-row' },
      el('div', { class: 'field' }, el('span', {}, '输入模态'), modalityChecklist('input_modalities', price?.input_modalities)),
      el('div', { class: 'field' }, el('span', {}, '输出模态'), modalityChecklist('output_modalities', price?.output_modalities))),
    field('思考支持', reasoningMode),
    el('div', { class: 'field' }, el('span', {}, '思考强度档位'), effortList),
  ], async form => {
    const data = new FormData(form);
    const intOrNull = key => {
      const raw = String(data.get(key) ?? '').trim();
      if (!raw) return null;
      const value = Number(raw);
      if (!Number.isInteger(value) || value < 1 || value > 100000000) throw new Error('Token 数量须为 1 至 100000000 的整数');
      return value;
    };
    const listOrNull = (key, order) => {
      const picked = new Set(data.getAll(key));
      const ordered = order.filter(item => picked.has(item));
      return ordered.length ? ordered : null;
    };
    const mode = data.get('reasoning_mode');
    const supports_reasoning = mode === 'supported' ? true : mode === 'unsupported' ? false : null;
    const reasoning_efforts = supports_reasoning === false ? null : listOrNull('reasoning_efforts', MODEL_EFFORTS);
    const replacement = {
      input: data.get('input') || null,
      output: data.get('output') || null,
      cache_read: data.get('cache_read') || null,
      cache_write: data.get('cache_write') || null,
      context_tokens: intOrNull('context_tokens'),
      max_output_tokens: intOrNull('max_output_tokens'),
      input_modalities: listOrNull('input_modalities', MODEL_MODALITIES),
      output_modalities: listOrNull('output_modalities', MODEL_MODALITIES),
      reasoning_efforts,
      supports_reasoning,
    };
    // The server answers this with a field-level validation list; say it here in plain words.
    if (Object.values(replacement).every(value => value === null)) throw new Error('至少填写一种单价或模型信息');
    const target = model ?? data.get('model').trim();
    afterSave(await modelPriceChange(model, price, target, replacement), target);
  }, '保存', false);
  if (!adding) return;
  submit.disabled = true;
  try {
    const { models, incomplete, coverage, notes } = await api('/pricing-models');
    const messages = [...(coverage !== 'ok' ? ['价格库暂不可用，暂时无法补录官方信息'] : []), ...(incomplete ? ['部分分组的模型清单暂不可用'] : []), ...(notes || [])];
    status.replaceChildren(...messages.map(message => el('p', {}, message)));
    if (coverage !== 'ok') return;
    const groups = ['有用量', '其他', '已补录'].map(label => el('optgroup', { label }));
    for (const { name, used, priced } of models) groups[priced ? 2 : used ? 0 : 1].append(el('option', { value: name, disabled: priced }, priced ? `${name} 已补录` : name));
    modelField.append(...groups);
    modelField.disabled = false; submit.disabled = false;
  } catch (error) { status.textContent = `模型清单读取失败：${errorText(error)}`; }
}
function pricingActions(name, edit, remove, reload = true, message = '') {
  return el('div', { class: 'button-group' }, button('编辑', edit, 'link'), button('删除', () => {
    if (confirm(`确认删除「${name}」？${message}`)) run(remove, '已删除', reload);
  }, 'link danger'));
}
function comparisonBasisCard(version, refreshGroup) {
  const panel = lazyCard(version, '价格比较基准', '', '正在读取折算基准…',
    () => api('/price-comparison', 'GET', undefined, { etag: true }), ({ data, etag }) => el('div', { class: 'card-body' },
      el('dl', { class: 'detail-grid' }, [['每 ¥1 对应的站内额度', data.credits_per_cny], ['每 US$1 对应的人民币金额', data.cny_per_usd], ['基准更新日期', data.effective_at ? fmtTime(data.effective_at) : null]].map(([label, value]) => el('div', { class: 'detail-item' }, el('dt', {}, label), el('dd', {}, value ?? '未设置')))),
      el('p', { class: 'caption mt-3' }, '用于价格比较与记账折算，不改变站点计费，也不是用户的实际支付汇率。'),
      button('编辑折算基准', () => modal('价格比较基准', [
        field('每 ¥1 对应的站内额度', input('credits_per_cny', data.credits_per_cny ?? '', 'number', { min: '0.00000001', step: 'any' })),
        field('每 US$1 对应的人民币金额', input('cny_per_usd', data.cny_per_usd ?? '', 'number', { min: '0.00000001', step: 'any' }), '留空可停用人民币比较。')
      ], async form => {
        const data = new FormData(form);
        await api('/price-comparison', 'PUT', Object.fromEntries(['credits_per_cny', 'cny_per_usd'].map(key => [key, data.get(key) || null])), { headers: etag ? { 'If-Match': etag } : {} });
        // Re-read only the basis and its ETag; the neighbouring allocation may be mid-edit.
        if (generation === version && panel.isConnected) {
          panel.replaceWith(comparisonBasisCard(version, refreshGroup));
          refreshGroup();
          toast('价格比较基准已保存');
        }
      }, '保存', false), 'small', { disabled: !etag })));
  return panel;
}
// A dated cost is posted by the server as part of the settings save; never POST a second manual entry.
function costItemsCard(version, load, refresh) {
  async function loadWithCategories() {
    const items = await load();
    const data = items.some(item => item.category) ? await api('/operations/categories') : {};
    return { items, names: new Map((data.items || []).map(c => [c.id, c.name])), platforms: new Map((data.subscription_platforms || []).map(p => [p.id, p.name])) };
  }
  return lazyCard(version, '成本项', '入账后，成本项名称将作为流水备注公开。',
    '正在读取成本项…', loadWithCategories, ({ items, names, platforms }) => items.length ? table(['名称', '分类', '周期', '原币金额', '站点额度', '折合每月（额度）', '支付方式', '支付日期', '自动记账', '操作'],
      items.map((item, i) => {
        const index = item.index ?? i;
        const remove = async () => { await costChange(item, index); if (refresh) await refresh(); };
        const actions = pricingActions(item.name, () => editCostItem(item, index, refresh), remove, !refresh,
          item.entry_id || item.recurring ? '已登记的付款会保留，不再产生新的定期流水。' : '');
        const state = item.original_amount == null ? '待补原币金额' : item.entry_state === 'voided' ? '付款已作废' : item.entry_id ? '已入账' : item.recurring ? '定期成本' : '预算';
        if (item.recurring_note && item.next_due) actions.append(button('核对并跳过', () => {
          if (!confirm(`已核对「${item.name}」从 ${item.next_due} 起的待处理账期？跳过不会登记支出，请按实际凭证另行记账。`)) return;
          run(async () => {
            await api(`/operations/cost-items/${encodeURIComponent(item.cost_id)}/skip-period`, 'POST', { next_due: item.next_due });
            if (refresh) await refresh();
          }, '已跳过待处理账期', !refresh);
        }, 'link'));
        const cadence = item.billing_month ? `每年 ${item.billing_month} 月 ${item.billing_day} 日` : `每月 ${item.billing_day} 日`;
        const schedule = item.recurring ? nameCell(cadence, [item.next_due && `下次记账：${item.next_due}`, item.recurring_note].filter(Boolean).join(' · ')) : '—';
        const label = item.category === 'subscription' ? el('span', {}, '官方订阅 · ', helperSubscriptionPlatform(item.subscription_platform, platforms.get(item.subscription_platform))) : names.get(item.category) || '待选分类';
        return row([nameCell(item.name, state), label, costPeriods[item.period], item.original_amount == null ? '未记录' : `${item.currency} ${item.original_amount}`,
          item.amount, monthlyAmount(item), costPaymentCell(item), [item.paid_at, item.paid_time].filter(Boolean).join(' ') || '—', schedule, actions]);
      })) : empty('暂无成本项'), [], button('＋ 新增成本项', () => editCostItem(null, null, refresh), 'primary'));
}
// Same window as upstream Pagination.vue: first, …, current ± 2, …, last.
function pageNumbers(current, last) {
  if (last <= 7) return Array.from({ length: last }, (_, i) => i + 1);
  const start = Math.max(2, current - 2), stop = Math.min(last - 1, current + 2);
  return [1, ...(start > 2 ? ['…'] : []), ...Array.from({ length: stop - start + 1 }, (_, i) => start + i), ...(stop < last - 1 ? ['…'] : []), last];
}
// Supplements list as compact rows: name and actions visible at a glance, the four info groups
// unfold inside. Paging repaints these three rows only, so other cards keep their data and state.
function modelSupplementsCard(version, refreshGroup) {
  const SIZE = 3;
  const view = { entries: [], etag: '', page: 1, open: new Set() };
  const body = el('div', {}, el('div', { class: 'loading' }, el('span', { class: 'spinner' }), '正在读取补录模型信息…'));
  const pagerWrap = el('div');
  const current = () => version === generation && authorized;
  function actionsFor(model, info) {
    const syncBtn = button('刷新同步', () => syncModel(model, () => view.etag, syncBtn, refresh), 'link');
    const group = pricingActions(model, () => editModelPrice(model, info, refresh),
      async () => refresh(await modelPriceChange(model, info)), false);
    group.prepend(syncBtn);
    return group;
  }
  function supplementRow(model, info) {
    const detailFields = [['单价 ($ / 1M)', formatModelPrices(info)], ['上下文 / 最大输出', formatTokenLimits(info)], ['模态', formatModelModalities(info)], ['思考强度', formatModelReasoning(info)]];
    const details = el('details', { class: 'supplement-item', ...(view.open.has(model) ? { open: true } : {}) },
      el('summary', { class: 'supplement-summary', title: model }, helperIcon('chevronRight', 'supplement-chevron'), el('span', { class: 'supplement-name' }, model)),
      el('dl', { class: 'detail-grid supplement-detail' }, detailFields.map(([label, value]) => el('div', { class: 'detail-item' }, el('dt', {}, label), el('dd', {}, value)))));
    details.addEventListener('toggle', () => { if (details.open) view.open.add(model); else view.open.delete(model); });
    return el('div', { class: 'supplement-row' }, details, el('div', { class: 'supplement-actions' }, actionsFor(model, info)));
  }
  function paint() {
    const total = view.entries.length;
    if (!total) { body.replaceChildren(empty('暂无补录模型信息')); pagerWrap.replaceChildren(); return; }
    const last = Math.max(1, Math.ceil(total / SIZE));
    view.page = Math.min(Math.max(1, view.page), last);
    const from = (view.page - 1) * SIZE, slice = view.entries.slice(from, from + SIZE);
    body.replaceChildren(el('div', { class: 'supplement-list' }, slice.map(([model, info]) => supplementRow(model, info))));
    if (total <= SIZE) { pagerWrap.replaceChildren(); return; }
    const refocus = pagerWrap.contains(document.activeElement);
    const summary = el('p', { class: 'table-pagination-summary' }, '显示第 ', el('span', {}, from + 1), ' 到 ', el('span', {}, from + slice.length), ' 条，共 ', el('span', {}, total), ' 条');
    const turn = page => { view.page = page; paint(); };
    const previous = el('button', { type: 'button', 'aria-label': '上一页', disabled: view.page === 1, onclick: () => turn(view.page - 1) }, helperIcon('chevronRight', 'table-page-chevron table-page-chevron-previous'));
    const next = el('button', { type: 'button', 'aria-label': '下一页', disabled: view.page === last, onclick: () => turn(view.page + 1) }, helperIcon('chevronRight', 'table-page-chevron'));
    const visible = pageNumbers(view.page, last);
    const numbers = el('span', { class: 'table-page-numbers' }, visible.map(n => typeof n === 'number'
      ? el('button', { type: 'button', 'data-page': n, ...(n === view.page ? { 'aria-current': 'page' } : {}), onclick: () => turn(n) }, n)
      : el('span', { class: 'table-page-ellipsis' }, n)));
    pagerWrap.replaceChildren(el('div', { class: 'table-pagination' }, el('div', { class: 'table-pagination-info' }, summary),
      el('nav', { class: 'table-page-nav', 'aria-label': '补录模型分页' }, previous, numbers, next)));
    if (refocus) pagerWrap.querySelector('[aria-current="page"]')?.focus({ preventScroll: true });
  }
  // Editing moves a model to the end (the delete-and-append write), so after save the entry is
  // revealed by name rather than by its old position; removals just clamp the current page.
  function applySettings(data, reveal) {
    view.entries = Object.entries(data?.model_prices || {});
    if (reveal) {
      const index = view.entries.findIndex(([key]) => key === reveal);
      if (index >= 0) view.page = Math.floor(index / SIZE) + 1;
    }
    paint();
  }
  // Both write endpoints already return the authoritative whole document and version.
  // Do not fetch it twice, and never let a slower initial GET replace a newer save.
  let written = false;
  function refresh({ data, etag }, reveal) {
    if (!current()) return;
    written = true;
    view.etag = etag || '';
    applySettings(data, reveal);
    refreshGroup();
  }
  api('/pricing-settings', 'GET', undefined, { etag: true }).then(({ data, etag }) => {
    if (written || !current()) return;
    view.etag = etag || '';
    applySettings(data);
  }).catch(error => {
    if (version !== generation) return;
    if (!authorized) { render(); return; }
    if (!written) body.replaceChildren(el('div', { class: 'card-body' }, notice(errorText(error), 'error')));
  });
  return card('模型官方信息补录', '展开模型查看单价、上下文、模态和思考强度。官方收录后可刷新同步。', [body, pagerWrap],
    button('＋ 补录模型信息', () => editModelPrice(undefined, undefined, refresh), 'primary'));
}
function selectedGroup() {
  const saved = state.modelMetricSelection;
  return saved?.site && saved.site === state.status.upstream_url ? saved.group : '';
}
function rememberGroup(id) {
  if (id) state.modelMetricSelection = { site: state.status.upstream_url, group: String(id) };
}
function modelMetricsCard(onSelect) {
  const body = el('div');
  const group = el('select', { class: 'input', 'aria-label': 'API Key 所属分组', hidden: true,
    onchange: () => onSelect(group.value) });
  const root = card('模型维度价格统计', '按分组合计全站余额扣费，不含订阅用量。', body, group);
  root.id = 'business-pricing';
  return {
    root,
    loading(id) {
      if (id) group.value = id;
      body.replaceChildren(el('div', { class: 'loading' }, el('span', { class: 'spinner' }), '正在读取统计数据…'));
    },
    failed(message) { body.replaceChildren(el('div', { class: 'card-body' }, notice(message, 'error'))); },
    show(data, selected) {
      group.replaceChildren(...data.groups.map(item => el('option', { value: String(item.id) }, item.name || `分组 #${item.id}`)));
      group.value = selected;
      group.hidden = !data.groups.length;
      if (group.hidden) { body.replaceChildren(empty('暂无可用于价格统计的公开按量分组')); return; }
      body.replaceChildren(...(data.group_estimate ? [helperGroupCosts.summary(data.group_estimate)] : []),
        ...metricsTable(data, 'models', group.selectedOptions[0].textContent));
    },
  };
}
function rankingRangeText(data) {
  const parse = value => {
    const match = typeof value === 'string' && /^(\d{4})-(\d{2})-(\d{2})$/.exec(value.trim());
    return match ? [Number(match[1]), Number(match[2]), Number(match[3])] : null;
  };
  const start = parse(data?.start_date), end = parse(data?.end_date);
  if (!start || !end) return '';
  const [sy, sm, sd] = start, [ey, em, ed] = end;
  const days = Math.round((Date.UTC(ey, em - 1, ed) - Date.UTC(sy, sm - 1, sd)) / 86400000) + 1;
  // The 30-day window is what this card actually queries: it wins over the month shape,
  // because a rolling window can coincide with the 1st–30th of a 31-day month.
  if (days === 30) {
    return sy === ey
      ? `近 30 天：${sy} 年 ${sm} 月 ${sd} 日至 ${em} 月 ${ed} 日`
      : `近 30 天：${sy} 年 ${sm} 月 ${sd} 日至 ${ey} 年 ${em} 月 ${ed} 日`;
  }
  // Only a range covering the whole calendar month is named after the month.
  const lastOfMonth = new Date(Date.UTC(ey, em, 0)).getUTCDate();
  if (sy === ey && sm === em && sd === 1 && ed === lastOfMonth) return `${sy} 年 ${sm} 月（${sm} 月 ${sd} 日至 ${em} 月 ${ed} 日）`;
  return `${data.start_date.trim()} 至 ${data.end_date.trim()}`;
}
function rankingMetricsCard(version) {
  const subtitle = el('span');
  const body = el('div', {}, el('div', { class: 'loading' }, el('span', { class: 'spinner' }), '正在读取统计数据…'));
  const node = card('用户用量排名', subtitle, body, el('a', { href: '#reward-rules', class: 'button small' }, '奖励规则', helperIcon('arrowRight')));
  const subtitleLine = node.querySelector('.card-header p');
  subtitleLine.hidden = true;
  api('/analytics/ranking').then(data => {
    if (version !== generation || !authorized) return;
    const text = rankingRangeText(data);
    subtitle.textContent = text;
    subtitleLine.hidden = !text;
    body.replaceChildren(...metricsTable(data, 'ranking').filter(item => item != null));
  }).catch(error => {
    if (version !== generation) return;
    if (!authorized) { render(); return; }
    subtitle.textContent = '';
    subtitleLine.hidden = true;
    body.replaceChildren(el('div', { class: 'card-body' }, notice(errorText(error), 'error')));
  });
  return node;
}
function settlementsPage() {
  let rules = [];
  return [el('section', { id: 'rewards-settlements', class: 'rules-section' }, lazyCard(generation, '月度结算记录',
    '按奖励规则时区的自然月结算，和近 30 天用量排名的周期不同。', '正在读取结算记录…',
    () => api('/settlements').catch(error => { throw new Error(`结算记录读取失败：${errorText(error)}`); }),
    data => settlementContent(data, rules, ''),
    [api('/automations').then(items => { if (Array.isArray(items)) rules = items; })]))];
}
function businessPage() {
  const version = generation;
  const alive = () => generation === version && authorized;
  const body = el('div', { class: 'card-body' });
  const details = modelMetricsCard(id => overview.loadGroup(id));
  const costs = pageController = helperGroupCosts.editor(body, api, id => {
    if (alive()) overview.loadGroup(String(id || ''));
  }, selectedGroup());
  const overview = helperBusiness.page({ api, alive, timezone: state.status.timezone, selection: selectedGroup(), details,
    onSelect(id) {
      if (!alive()) return;
      if (!id) { state.modelMetricSelection = null; return; }
      rememberGroup(id);
      costs.follow(id); // An open draft always wins over a pick in the report.
    } });
  const refreshGroup = () => { if (alive()) overview.loadGroup(selectedGroup()); };
  const extras = el('div', { class: 'overview-grid items-start' }, comparisonBasisCard(version, refreshGroup));
  let supplements = modelSupplementsCard(version, refreshGroup);
  extras.append(supplements);
  const operations = operationsPage(overview.readLedger, (currentMonth, changedCosts) => {
    if (!alive()) return;
    if (!currentMonth) overview.refreshCash();
    refreshGroup();
    costs.refreshIfClean();
    if (changedCosts) {
      const latest = modelSupplementsCard(version, refreshGroup);
      supplements.replaceWith(latest); supplements = latest;
    }
  });
  return [overview.cash, overview.group, details.root, operations,
    el('section', { id: 'business-costs', class: 'rules-section' },
      card('分组月费', '基础月费加上全站运维分摊，用于估算回本倍率，不改实际费率。', body,
        el('a', { href: '#pricing', class: 'button small' }, '查看分组回本', helperIcon('arrowRight'))), extras)];
}
const OPERATION_CATEGORIES = {
  income: { recharge: '用户充值', other_income: '其他收入' },
  expense: { subscription: '官方订阅', servers: '服务器', network: '网络', electricity: '电费', maintenance: '运维', refund: '退款', fees: '手续费', other_expense: '其他支出' }
};
function editOperation(refresh, item = null, linked = null, labels = {}) {
  const select = (name, values, current) => {
    const control = el('select', { name, required: true }, Object.entries(values).map(([value, label]) => el('option', { value }, label)));
    control.value = current || Object.keys(values)[0];
    return control;
  };
  const direction = select('direction', { income: '收入', expense: '支出' }, item?.direction || linked?.direction);
  const categories = { ...OPERATION_CATEGORIES, expense: { ...OPERATION_CATEGORIES.expense } };
  // Keep a receipt's historical public category, even when no longer offered on new costs.
  if (item?.direction === 'expense' && item.category && !Object.hasOwn(categories.expense, item.category)) {
    categories.expense[item.category] = Object.hasOwn(labels, item.category) ? labels[item.category] : '待选分类';
  }
  const category = select('category', categories[direction.value], item?.category || linked?.category);
  if (linked) { direction.disabled = true; category.disabled = true; }
  if (item?.source === 'recurring_cost') direction.disabled = true;
  const platform = subscriptionPlatformField(category, item?.subscription_platform, item?.category === 'subscription' && !item.subscription_platform);
  const platformStatus = el('small', { class: 'caption', role: 'status' });
  let platformsReady = false, platformPending = false;
  async function refreshPlatforms() {
    platform.sync();
    platformStatus.hidden = category.value !== 'subscription';
    if (platformStatus.hidden || platformsReady || platformPending) return;
    platformPending = true;
    try { const result = await api('/operations/categories'); platform.populate(result.subscription_platforms); platformsReady = true; platformStatus.textContent = ''; }
    catch (error) { platformStatus.textContent = `平台读取失败：${errorText(error)}。请重新选择官方订阅重试。`; }
    finally { platformPending = false; }
  }
  category.addEventListener('change', refreshPlatforms);
  direction.addEventListener('change', () => {
    category.replaceChildren(...Object.entries(categories[direction.value]).map(([value, label]) => el('option', { value }, label)));
    platform.changed(); refreshPlatforms();
  });
  refreshPlatforms();
  const orderId = linked?.order_id ?? item?.order_id;
  // The discounted amount is an expense-only figure in the same original currency; income never carries it.
  const discountedInput = input('discounted_amount', item?.direction === 'expense' && item?.discounted_original_amount != null ? item.discounted_original_amount : '', 'text', { inputmode: 'decimal', pattern: '[0-9]+([.][0-9]{1,2})?', placeholder: '留空默认同原币金额' });
  const discountedField = field('折扣后金额（仅管理端）', discountedInput);
  const amountCaption = el('p', { class: 'caption' });
  const syncDiscounted = () => {
    const expense = direction.value === 'expense';
    discountedField.hidden = !expense;
    discountedInput.disabled = !expense;
    if (!expense) discountedInput.value = '';
    amountCaption.textContent = expense
      ? '原币金额按凭证填写折扣前原价（用于对外统计、订阅和运维费用分摊）；实付有折扣时，在折扣后金额填写同币种实际支付金额，留空默认与原币金额一致。美元按折算基准换算成人民币入账。'
      : '按凭证填写实际收到的原币金额。美元按折算基准换算成人民币入账。';
  };
  direction.addEventListener('change', syncDiscounted);
  syncDiscounted();
  const reference = input('reference', item?.reference ?? '', 'text', { maxlength: 200 });
  const referenceField = field('凭证编号（仅管理端）', reference);
  if (orderId != null) {
    const help = el('small');
    referenceField.append(help);
    const updateEvidence = () => {
      const refund = category.value === 'refund';
      reference.required = refund || Boolean(linked);
      if (reference.required) reference.pattern = '.*\\S.*'; else reference.removeAttribute('pattern');
      help.textContent = `关联订单 #${orderId}。` + (refund
        ? '必填本次退款的凭证编号，不是原订单号。同一订单分次退款时，每笔填写各自的退款流水号。'
        : linked ? '必填本次实收的凭证编号。' : '可填写收支凭证编号。');
    };
    direction.addEventListener('change', updateEvidence);
    category.addEventListener('change', updateEvidence);
    updateEvidence();
  }
  const siteDate = new Intl.DateTimeFormat('sv-SE', { timeZone: state.status.timezone || 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date());
  const synced = item?.source === 'order';
  let key;
  modal(item ? '编辑收支记录' : linked?.category === 'refund' ? '登记实际退款' : '记一笔', [
    el('div', { class: 'field-row' }, field('收支方向', direction), field('分类', category)), platform.root, platformStatus,
    el('div', { class: 'field-row' }, currencyField(item?.currency || 'CNY'),
      field('原币金额', input('amount', item?.original_amount ?? (item?.currency === 'USD' ? '' : item?.amount) ?? '', 'text', { required: true, inputmode: 'decimal', pattern: '[0-9]+([.][0-9]{1,2})?' }))),
    discountedField,
    el('div', { class: 'field-row items-start' }, field('支付日期', input('date', item?.date ?? linked?.date ?? siteDate, 'date', { required: !synced, readonly: synced })),
      field(synced ? '支付时间（订单同步）' : '支付时间（站点时区，选填）', input('paid_time', item?.paid_time || '', 'time', { readonly: synced }),
        item ? null : '留空自动填入保存时的站点时间。')),
    amountCaption,
    el('div', { class: 'field-row' }, paymentMethodField(item), referenceField),
    field('备注（公开）', textArea('note', item?.note ?? '', { maxlength: 500 }), '已有和新增备注均在「站点收支公开」显示，请勿填写个人信息或凭证。'),
    item ? field('更正原因', input('reason', '', 'text', { required: true, maxlength: 160 })) : null
  ], async form => {
    const data = new FormData(form);
    const value = Object.fromEntries(['currency', 'amount', 'date', 'payment_icon', 'payment_method', 'reference', 'note'].map(name => [name, String(data.get(name) ?? '').trim()]));
    Object.assign(value, { direction: direction.value, category: category.value, paid_time: data.get('paid_time') || null }, platformValue(data));
    if (direction.value === 'expense') {
      // An empty field on an expense means no discount: null explicitly clears a previously saved one.
      const rawDiscount = String(data.get('discounted_amount') ?? '').trim();
      value.discounted_amount = rawDiscount === '' ? null : rawDiscount;
    }
    if (orderId != null) value.order_id = orderId;
    if (item) await api(`/operations/entries/${encodeURIComponent(item.id)}`, 'PUT', { ...value, revision: item.revision, reason: data.get('reason') });
    else {
      // Keep the same attempt key when retrying a network-ambiguous save in this editor.
      key ??= paymentAttemptId();
      await api('/operations/entries', 'POST', value, { headers: { 'Idempotency-Key': key } });
    }
    toast('收支记录已保存');
    await refresh();
  }, '保存', false);
}
function operationsPage(readLedger, onChanged) {
  const container = el('div', { id: 'business-operations' });
  const version = generation;
  let period;
  async function refresh(changedCosts = false) {
    if (version !== generation || !authorized) return;
    await view.refresh();
    onChanged(period === helperOperationsView.period.monthKey(new Date(), state.status.timezone), changedCosts === true);
  }
  const view = helperOperationsView(container, {
    request: query => { period = query.get('period'); return readLedger(query); }, admin: true, timezone: state.status.timezone,
    actions: {
      create() { editOperation(refresh); return false; },
      importBill() { openBillImport(refresh); return false; },
      edit(item, data) {
        if (item.source === 'cost_item') openLinkedCost(item);
        else editOperation(refresh, item, null, data.category_labels);
        return false;
      },
      void(item) {
        modal('作废收支记录', [el('p', { class: 'caption' }, '作废后不计入合计，原记录和原因会保留。'),
          field('作废原因', input('reason', '', 'text', { required: true, maxlength: 160 }))], async form => {
          await api(`/operations/entries/${encodeURIComponent(item.id)}/void`, 'POST', { revision: item.revision, reason: new FormData(form).get('reason') });
          toast('记录已作废'); await (item.source === 'cost_item' ? refreshCosts() : refresh());
        }, '确认作废', false);
        return false;
      },
      async sync() {
        if (!confirm('读取 sub2api 订单并核对实收记录？不会修改上游订单或余额。')) return false;
        try {
          const result = await api('/operations/sync', 'POST', {});
          toast(`订单核对结束，本次新增 ${result.booked ?? 0} 笔实收`);
          await refresh(); return false;
        } catch (error) {
          await refresh(); // Even a failed scan updates the data-quality state, not the last complete totals.
          throw error;
        }
      },
      review({ count }, data) {
        const records = Array.isArray(data?.unresolved) ? data.unresolved : [];
        editor.replaceChildren(el('div', { class: 'dialog-header' }, el('h2', {}, '待核对订单'), button('✕', () => editor.close(), 'ghost', { 'aria-label': '关闭' })),
          el('div', { class: 'dialog-body' }, records.length ? [
            el('p', { class: 'caption' }, `全站待核对 ${count} 笔${count > records.length ? `，显示最近 ${records.length} 笔` : ''}。请按凭证选择原币并填写实收或实退金额，汇总以人民币展示。`),
            table(['订单', '收款日期', '状态', '处理'], records.map(record => {
              const booked = record.entry_id != null;
              const canBook = !booked || ['refunded', 'refund_partial', 'refund_failed'].includes(record.review);
              const book = button(booked ? '登记实际退款' : '补记实收', () => {
                editor.close(); editOperation(refresh, null, { order_id: record.order_id, direction: booked ? 'expense' : 'income', category: booked ? 'refund' : 'recharge', date: booked ? undefined : record.paid_date });
              }, 'small');
              const acknowledge = button('确认无需入账', () => {
                editor.close(); modal('核对订单', [field('核对原因', input('reason', '', 'text', { required: true, maxlength: 200 }))], async form => {
                  await api(`/operations/orders/${encodeURIComponent(record.order_id)}/acknowledge`, 'POST', { reason: new FormData(form).get('reason') });
                  toast('已记录核对结果'); await refresh();
                }, '确认', false);
              }, 'small');
              return row([`#${record.order_id}`, record.paid_date || '—', record.review_text || '需核对实际人民币金额',
                el('div', { class: 'button-group' }, canBook ? book : null, acknowledge)]);
            }))
          ] : empty('没有可展示的待核对订单')));
        editor.showModal();
        return false;
      }
    }
  });
  const costs = el('div', { class: 'mt-3' });
  const loadCosts = () => api('/operations/cost-items').then(data => data.items);
  const drawCosts = () => costs.replaceChildren(costItemsCard(version, loadCosts, refreshCosts));
  async function openLinkedCost(entry) {
    const body = el('div', { class: 'dialog-body', role: 'status' }, '正在读取关联成本项…');
    editor.replaceChildren(el('div', { class: 'dialog-header' }, el('h2', {}, '编辑成本项'), button('✕', () => editor.close(), 'ghost', { 'aria-label': '关闭' })), body);
    editor.showModal();
    const current = () => editor.open && editor.contains(body) && version === generation;
    try {
      const found = (await loadCosts()).find(cost => cost.entry_id === entry.id);
      if (!current()) return;
      const needsPlatform = entry.category === 'subscription' && !entry.subscription_platform;
      if (needsPlatform || ((!found || found.billing_day) && entry.category === 'unclassified')) {
        modal(needsPlatform ? '补选订阅平台' : '补选历史付款分类', [notice('只补选本笔流水的公开信息，不改金额、日期、汇率或未来的计划。'),
          costCategoryField(needsPlatform ? 'subscription' : null, null, { fixed: needsPlatform })], async form => {
          const data = new FormData(form);
          await api(`/operations/entries/${entry.id}/cost-category`, 'PUT', { category: needsPlatform ? 'subscription' : data.get('category'), revision: entry.revision, ...platformValue(data) });
          await refreshCosts();
        }, '保存', false);
      } else if (found?.billing_day) body.replaceChildren(notice('这笔付款早于定期计划，编辑模板不会更正这笔流水。请关闭后在成本项中修改未来的计划；需要撤销本笔付款时请使用「作废」。'));
      else if (found) editCostItem(found, found.index, refreshCosts);
      else body.replaceChildren(notice('关联成本项已移除。要撤销历史支出，请关闭后使用流水上的「作废」。'));
    } catch (error) { if (current()) body.replaceChildren(notice(errorText(error), 'error')); }
  }
  async function refreshCosts() {
    if (version !== generation || !authorized) return;
    drawCosts(); // Keep the selected period and page while updating the ledger and shared costs.
    await refresh(true);
  }
  drawCosts();
  container.append(costs);
  // Keep only the active chart's ResizeObserver and listeners when switching console tabs.
  operationsView = view;
  container.prepend(el('h2', { class: 'mb-2' }, '运营流水'));
  return container;
}
async function modulesPage() {
  const modulePageGeneration = generation;
  const [modules, menu] = await Promise.allSettled([api('/modules'), api('/menu-settings')]);
  if (modulePageGeneration !== generation) return [];
  const alive = () => modulePageGeneration === generation && authorized;
  const holder = el('div', { class: 'module-holder' });
  const menuCard = helperAppearance.menuCard(menu.value, menu.status === 'rejected' ? errorText(menu.reason) : '', alive, data => {
    // Only a confirmed save changes copy targets, never an address draft.
    if (data.modules) state.modules = data.modules;
    draw(data);
  });
  function draw(settings) {
    holder.replaceChildren(...moduleGrid(modulePageGeneration, settings, menuCard));
  }
  if (modules.status === 'fulfilled') { state.modules = modules.value; draw(menu.value); }
  else holder.append(notice(`功能设置读取失败：${errorText(modules.reason)}`, 'error'));
  return [holder, menuCard];
}
function moduleGrid(modulePageGeneration, settings, menuCard) {
  const savedOrigin = helperAppearance.validOrigin(settings?.public_origin ?? state.status.public_url);
  const feedback = el('div', { role: 'status', 'aria-live': 'polite' });
  const switches = [];
  let busy = false;
  function setFeedback(text) { feedback.replaceChildren(notice(text, 'warning')); }
  // Upstream lists a custom menu item either for users (and an admin's personal section) or for admins only.
  const placementOf = key => state.modules.visibility?.[key] === 'admin' ? 'admin' : 'user';
  const placements = [];
  const revokeHint = '免登录公开链接也将关闭；重新上线或移回用户端不会自动恢复。';
  const ledgerHint = '用户将看到已有和新增流水的备注全文，包括入账时写入的成本项名称。请先核对是否有敏感信息。';
  async function saveModules(changes, message) {
    busy = true; menuCard.lock(true); paint();
    // Consent to public access is never part of an ordinary module save, even from a stale tab.
    const { guide_public, ...modules } = state.modules;
    try {
      const saved = await api('/modules', 'PUT', { ...modules, ...changes });
      if (generation !== modulePageGeneration) return;
      state.modules = saved;
      toast(message);
      // Preserve the menu form, including a URL being edited, while reading back sync status.
      await menuCard.recheck();
    } catch (error) {
      setFeedback(['功能状态未确认。', el('a', { href: '#menu', class: 'button link' }, '检查菜单设置')]);
      throw error;
    } finally { busy = false; menuCard.lock(false); paint(); }
  }
  function placement(key, title) {
    const name = `module-placement-${key}`;
    // One control is one statement of the page's whole placement; a cancelled or failed save restores it.
    const sync = () => { for (const input of placements) if (input.name === name) input.checked = input.value === placementOf(key); };
    return el('div', { class: 'module-placement' },
      el('span', { class: 'module-placement-label', id: `${name}-label` }, '显示位置'),
      el('div', { class: 'segmented', role: 'radiogroup', 'aria-labelledby': `${name}-label` }, [['user', '用户端'], ['admin', '管理员端']].map(([value, label]) => {
        const input = el('input', { type: 'radio', name, value, checked: placementOf(key) === value, onchange: async event => {
          const target = event.target.value;
          if (target === placementOf(key)) return;
          const wording = target === 'admin' ? '移到管理员端？普通用户将无法再打开该页面' : '移回用户端';
          const hint = key === 'guide' && target === 'admin' ? `\n${revokeHint}`
            : key === 'operations' && target === 'user' ? `\n${ledgerHint}` : '';
          if (!confirm(`确认将「${title}」${wording}，并同步上游菜单？${hint}`)) { sync(); return; }
          try { await saveModules({ visibility: { ...(state.modules.visibility || {}), [key]: target } }, `「${title}」已${target === 'admin' ? '移到管理员端' : '移回用户端'}，菜单已同步`); }
          catch (error) { sync(); toast(errorText(error), true); }
        } });
        placements.push(input);
        return el('label', { class: 'segment' }, input, el('span', {}, label));
      })));
  }
  function moduleOption(key, label, checked, action) {
    const toggle = switcher(checked, value => action(value, control), '', () => disabled(key));
    const control = toggle.querySelector('input');
    control.setAttribute('aria-label', label);
    switches.push({ control, key });
    return el('div', { class: 'module-option' }, el('span', {}, label), toggle);
  }
  function rankingAdmins() {
    return moduleOption('ranking', '管理员参与排名', state.modules.ranking_admins !== false, (value, control) => {
      if (!confirm(value ? '确认让管理员参与排名与月度奖励？' : '确认让管理员退出排名与月度奖励？已冻结的结算不受影响。')) { control.checked = !value; return; }
      return saveModules({ ranking_admins: value }, value ? '管理员已参与排名与奖励' : '管理员已退出排名与奖励');
    });
  }
  function referencePrices() {
    return moduleOption('catalog', '显示参考价', state.modules.catalog_prices !== false, value => saveModules({ catalog_prices: value }, value ? '已显示参考价' : '已隐藏参考价'));
  }
  // A public link must match the server's independently verified origin, even during menu outages.
  const publicGuideOrigin = () => savedOrigin && (settings || state.status).guide_public_url === `${savedOrigin}/_helper/guide` ? savedOrigin : '';
  const guidePublicDisabled = () => busy || (state.modules.guide_public !== true &&
    (!state.modules.guide || placementOf('guide') !== 'user' || !publicGuideOrigin()));
  const guidePublicLabel = '允许免登录访问';
  const guidePublicToggle = switcher(state.modules.guide_public === true, async value => {
    busy = true; menuCard.lock(true); paint();
    try {
      const headers = {};
      if (value) {
        const { etag } = await api('/guide', 'GET', undefined, { etag: true });
        if (!guidePublicControl.isConnected) return;
        if (!etag) throw new Error('无法核对教程版本，请刷新后重试。');
        if (!confirm('允许免登录访问「使用前必读」？任何人都能阅读正文、查看截图并打开已填写的状态页地址。请先确认其中没有密钥、用户资料或内部地址。')) return;
        headers['If-Match'] = etag;
      }
      const saved = await api('/modules', 'PUT', { guide_public: value }, { headers });
      if (generation !== modulePageGeneration) return;
      if (saved?.guide_public !== value) throw new Error('公开状态未确认，请刷新核对。');
      state.modules.guide_public = value;
      toast(value ? '已开启免登录访问' : '已关闭免登录访问');
    } catch (error) {
      // A lost response can follow a committed write. Read the local switch, not upstream menus.
      if (generation !== modulePageGeneration) return;
      try {
        const actual = await api('/modules');
        if (generation !== modulePageGeneration) return;
        if (typeof actual?.guide_public !== 'boolean') throw new Error();
        state.modules.guide_public = actual.guide_public;
      } catch (_) { setFeedback('无法确认免登录访问是否已变更。请刷新核对后再分享链接或修改指南。', true); }
      toast(errorText(error), true);
    } finally { busy = false; menuCard.lock(false); paint(); }
  }, '', guidePublicDisabled);
  const guidePublicControl = guidePublicToggle.querySelector('input');
  guidePublicControl.setAttribute('aria-label', guidePublicLabel);
  const guidePublicHint = el('div', { id: 'guide-public-hint', class: 'module-guide-hint', popover: 'auto' });
  const guideHelp = el('button', { type: 'button', class: 'module-guide-help', 'aria-label': '免登录访问说明',
    popovertarget: guidePublicHint.id }, helperIcon('infoCircle'));
  guidePublicControl.setAttribute('aria-describedby', guidePublicHint.id);
  const publicLink = el('a', { class: 'module-url-text', target: '_blank', rel: 'noopener noreferrer', 'aria-label': '在新标签页打开公开指南' });
  const publicCopy = el('button', { type: 'button', title: '复制公开链接', 'aria-label': '复制公开链接', onclick: async () => {
    const copied = await copyText(publicLink.href); toast(copied ? '已复制公开链接' : '复制失败，请手动复制', !copied);
  } }, helperIcon('clipboard'));
  const publicLinkBox = el('div', { class: 'module-url module-public-link' }, publicLink, publicCopy);
  function paint() {
    const isPublic = state.modules.guide_public === true, publicOrigin = publicGuideOrigin();
    guidePublicControl.checked = isPublic;
    guidePublicControl.disabled = guidePublicDisabled();
    guidePublicHint.textContent = isPublic ? (publicOrigin ? '' : '免登录访问已开启。当前无法核对公开地址，仍可关闭访问。') :
      !state.modules.guide || placementOf('guide') !== 'user' ? '先启用本页并将显示位置设为用户端，才能公开。' :
      !publicOrigin ? '请先核对并保存访问域名，再开启免登录访问。' : '未开启时，只能从登录后的菜单访问。';
    guideHelp.hidden = !guidePublicHint.textContent;
    guideHelp.title = guidePublicHint.textContent;
    publicLinkBox.hidden = !(isPublic && publicOrigin);
    if (publicLinkBox.hidden) { publicLink.removeAttribute('href'); publicLink.removeAttribute('title'); publicLink.textContent = ''; }
    else { publicLink.href = `${publicOrigin}/_helper/guide`; publicLink.textContent = '公开链接'; publicLink.title = '免登录，只读：' + publicLink.href; }
    for (const { control, key } of switches) control.disabled = disabled(key);
    for (const input of placements) input.disabled = disabled(input.name.replace('module-placement-', ''));
  }
  function disabled(key) { return busy || (!settings?.ready && !state.modules[key]); }
  const definitions = [ ['benchmark', 'sparkles', '智商检测'], ['pricing', 'chartBar', '模型价格统计'], ['ranking', 'trophy', '用户用量排名'], ['catalog', 'cube', '可用模型'], ['operations', 'creditCard', '站点收支公开'], ['guide', 'infoCircle', '使用前必读'], ['polls', 'checkCircle', '公告投票'] ];
  function managePolls() {
    const list = el('div', { class: 'dialog-body' });
    editor.replaceChildren(el('div', { class: 'dialog-header' }, el('h2', {}, '管理投票'),
      button('✕', () => editor.close(), 'ghost', { 'aria-label': '关闭' })), list);
    editor.showModal();
    helperPolls.manage(list, api);
  }
  const cards = el('div', { class: 'module-grid' }, definitions.map(([key, icon, title]) => {
    const toggle = switcher(state.modules[key], async value => {
        const hint = key === 'guide' && !value ? `\n${revokeHint}`
          : key === 'operations' && value && placementOf(key) === 'user' ? `\n${ledgerHint}` : '';
        if (!confirm(`确认${value ? '上线' : '下线'}「${title}」并同步上游菜单？${hint}`)) throw new Error('已取消操作');
        await saveModules({ [key]: value }, '功能状态与上游菜单已确认同步');
      }, `启用${title}`, () => disabled(key));
    switches.push({ control: toggle.querySelector('input'), key });
    const url = savedOrigin && `${savedOrigin}/_helper/features/${key}`;
    const copy = button(helperIcon('link'), async () => {
      if (await copyText(url)) toast('已复制链接');
      else window.prompt('请手动复制菜单链接', url);
    }, 'module-tool', { title: url ? `复制菜单链接：${url}` : '请先设置菜单访问地址', 'aria-label': '复制链接', disabled: !url });
    const edit = (label, action) => button(helperIcon('edit'), action, 'module-tool', { title: label, 'aria-label': label });
    const link = (href, label) => el('a', { class: 'button module-tool', href, title: label, 'aria-label': label }, helperIcon('cog'));
    const tools = {
      benchmark: () => link('#analytics', '配置测评'), pricing: () => link('#costs', '成本与定价'),
      ranking: () => link('#rewards', '查看排名'), operations: () => link('#operations', '查看运营流水'),
      guide: () => edit('编辑图文', () => helperOnboarding.edit(api)), polls: () => edit('管理投票', managePolls)
    };
    return el('section', { class: 'card module-card', 'data-module': key },
      el('div', { class: 'module-head' },
        el('h2', {}, el('span', { class: 'module-icon' }, helperIcon(icon)), title),
        el('div', { class: 'module-tools' }, tools[key]?.(), copy, toggle)),
      placement(key, title),
      key === 'catalog' ? referencePrices() : key === 'ranking' ? rankingAdmins() : key === 'guide'
        ? el('div', { class: 'module-option' }, el('div', { class: 'flex items-center gap-1.5' },
          guidePublicLabel, guideHelp, guidePublicHint, publicLinkBox), guidePublicToggle)
        : el('p', { class: 'module-hint' }, { benchmark: '展示同题对比与模型作品', pricing: '展示分组回本、成本分摊与模型比价',
          operations: '公开收支、交易时间与流水备注', polls: '在原站公告中插入投票' }[key]));
  }));
  menuCard.onBusy = locked => { busy = locked; paint(); };
  paint();
  return [feedback, cards];
}
function extractRows(data, keys) {
  if (Array.isArray(data)) return data;
  for (const key of keys) if (Array.isArray(data?.[key])) return data[key];
  if (data && typeof data === 'object') {
    for (const value of Object.values(data)) if (Array.isArray(value)) return value;
  }
  return [];
}
// Captions for the metric tables; unknown keys keep their raw name.
const METRIC_LABELS = { model: '模型', model_name: '模型', name: '名称', rank: '排名', username: '用户', email: '邮箱', user_id: '用户 ID', requests: '请求数', request_count: '请求数', input_tokens: '输入 Token', output_tokens: '输出 Token', cache_tokens: '缓存 Token', cache_read_tokens: '缓存读取 Token', cache_creation_tokens: '缓存写入 Token', tokens: 'Token', total_tokens: '总 Token', cost: '站内标准计费', total_cost: '站内计费', actual_cost: '用量扣费（额度）', site_cny: '本站折算价', reference_cny: '参考用量价', difference_cny: '价格对比', account_cost: '上游账号记账成本', percentage: '占比' };
const MONEY_TITLES = {
  actual_cost: '本次用量扣除的站内额度，不是充值金额。', site_cny: '按当前站内额度基准折算，不是用户个人实付。',
  reference_cny: '按对应 Token 用量和公开或补录参考单价估算，折算为人民币。', difference_cny: '同一批用量的本站折算价与参考价的对比，不代表盈亏。',
  cost: 'sub2api 的站内计费基数。', account_cost: 'sub2api 的账号侧记账数据，不是供应商发票，不计入价格对比。'
};
const METRIC_USAGE = {
  models: ['requests', 'request_count', 'input_tokens', 'output_tokens', 'cache_read_tokens', 'cache_creation_tokens', 'cache_tokens', 'tokens', 'total_tokens', 'actual_cost', 'site_cny', 'reference_cny', 'difference_cny', 'cost', 'total_cost', 'account_cost', 'percentage'],
  ranking: ['requests', 'request_count', 'input_tokens', 'output_tokens', 'cache_tokens', 'tokens', 'total_tokens', 'cost', 'total_cost', 'actual_cost']
};
const METRIC_TOP = ['metric-top-1', 'metric-top-2', 'metric-top-3'];
const PAGE_SIZES = [10, 20, 50];
// The server's JSON field order never shapes the table: scalar fields are gathered from every row,
// known columns take a fixed order, the rest sort by name, and the numeric user ID closes the ranking.
function metricColumns(rows, kind) {
  const present = new Set();
  for (const item of rows) if (item && typeof item === 'object') for (const [key, value] of Object.entries(item)) {
    if (value === null ? Object.hasOwn(MONEY_TITLES, key) : typeof value !== 'object') present.add(key);
  }
  const ranking = kind === 'ranking';
  // Column 0 names the row: the model, or for the ranking the user's email (username when the data has none).
  const identity = (ranking ? ['email', 'username'] : ['model', 'model_name', 'name']).find(key => present.has(key));
  const known = [identity, ...(ranking ? ['rank', 'username'] : []), ...(METRIC_USAGE[kind] || METRIC_USAGE.models)].filter(key => present.has(key));
  const last = ranking && present.has('user_id') ? ['user_id'] : [];
  const rest = [...present].filter(key => !known.includes(key) && !last.includes(key)).sort((a, b) => (a < b ? -1 : a > b ? 1 : 0));
  return [...new Set(known), ...rest, ...last];
}
function compactNumber(n) {
  if (n >= 1e9) return (n / 1e9).toFixed(1) + 'B';
  if (n >= 1e6) return (n / 1e6).toFixed(1) + 'M';
  if (n >= 1e3) return (n / 1e3).toFixed(1) + 'K';
  return String(n);
}
function priceDetailButton(text, kind, row, summary) {
  const trigger = el('button', { type: 'button' }, text);
  helperPriceDetail.attach(trigger, kind, row, summary);
  return trigger;
}
function metricCell(item, key, pinned, summary) {
  const comparison = item.comparison;
  const explained = (kind, text) => el('td', {}, priceDetailButton(text, kind, item, summary));
  if (key === 'difference_cny') {
    if (comparison?.status !== 'ok' || comparison.site_cny == null || comparison.reference_cny == null || comparison.difference_cny == null) {
      return explained('difference', comparison?.missing?.site_cny || comparison?.missing?.reference_cny || '暂无法比较');
    }
    const value = Number(comparison.difference_cny);
    const reference = comparison.source === 'custom' ? '补录参考价' : '官方参考价';
    const percent = comparison.percent == null ? '' : `（${Math.abs(Number(comparison.percent))}%）`;
    return explained('difference', value === 0 ? `与${reference}持平` : `比${reference}${value < 0 ? '便宜' : '贵'} ¥${comparison.difference_cny.replace(/^-/, '')}${percent}`);
  }
  if (key === 'site_cny' || key === 'reference_cny') {
    const value = comparison?.[key];
    const reason = comparison?.missing?.[key] || '无折算数据';
    const amount = value != null ? `¥${value}` : key === 'reference_cny' && comparison?.reference_usd != null ? `US$${comparison.reference_usd}（${reason}）` : reason;
    return explained(key === 'site_cny' ? 'site' : 'reference', amount + (key === 'reference_cny' && comparison?.source === 'custom' ? '（管理员补录）' : ''));
  }
  // A user without an email on file is still named in the pinned column, whose title keeps the full text on hover.
  const value = pinned && key === 'email' ? item.email || item.username : item[key];
  if (value != null && Number.isFinite(Number(value))) {
    if (key === 'requests' || key === 'request_count' || /(^|_)tokens$/.test(key)) return el('td', { title: String(value) }, compactNumber(Number(value)));
    if (Object.hasOwn(MONEY_TITLES, key)) return el('td', { title: String(value) }, Number(value).toFixed(4));
  }
  const text = typeof value === 'number' ? (/cost/.test(key) ? `$${value.toFixed(4)}` : value.toLocaleString('zh-CN', { maximumFractionDigits: 2 })) : String(value ?? '—');
  return el('td', pinned ? { class: 'sticky-col', title: text } : {}, text);
}
function metricsTable(data, kind, groupName) {
  const source = extractRows(data, kind === 'ranking' ? ['ranking', 'users', 'items'] : ['models', 'items', 'stats']);
  const pricing = kind === 'models' ? data?.pricing : null;
  const comparison = kind === 'models' ? data?.comparison : null;
  const basis = comparison?.basis;
  const hasBasis = Number(basis?.credits_per_cny) > 0 && Number(basis?.cny_per_usd) > 0;
  const captions = [pricing?.coverage === 'unavailable' && '公开价格库暂不可用。',
    comparison?.reference_bundled && `使用内置参考价 · 公开目录快照 ${fmtTime(comparison.reference_at)}（非实时）。`,
    comparison?.reference_stale && `使用上次核验的公开价格库缓存 · ${fmtTime(comparison.reference_at)}。`,
    comparison && comparison.scope !== 'standard' && '请选择可确认按量计费的分组，以比较本站与参考价。',
    comparison && !hasBasis && '未设置折算基准，暂无法比较。',
    hasBasis && `折算基准：¥1 = ${basis.credits_per_cny} 额度，US$1 = ¥${basis.cny_per_usd}${basis.effective_at ? ` · ${fmtTime(basis.effective_at)}` : ''}`]
    .filter(Boolean).map(message => el('p', { class: 'caption px-5 py-1' }, message));
  if (!source.length) return [empty('暂无统计数据'), ...captions];
  const overview = [];
  if (comparison) {
    const range = data.start_date && data.end_date ? `${data.start_date} 至 ${data.end_date}` : '近 30 天';
    const details = [el('p', { class: 'caption' }, `比较范围：${groupName} · ${range} · 全组用户的余额扣费`)];
    const official = comparison.official;
    const amount = v => (typeof v === 'number' || (typeof v === 'string' && v.trim() !== '')) && Number.isFinite(Number(v));
    const deduction = totals => amount(totals.actual_cost) ? `（扣 ${totals.actual_cost} 额度）` : '';
    if (comparison.scope === 'standard' && hasBasis && official?.rows > 0 && [official.site_cny, official.reference_cny, official.difference_cny].every(amount)) {
      const diff = Number(official.difference_cny), pct = Math.abs(Number(official.percent));
      const share = Number(official.reference_cny) > 0 && amount(official.percent) ? `（${pct === 0 ? '＜0.01' : pct}%）` : '';
      const headline = diff === 0 ? '预计与官方持平' : `预计${diff < 0 ? '节省' : '多花'} ¥${String(official.difference_cny).replace(/^-/, '')}${share}`;
      details.push(el('h3', { class: 'stat-value', 'aria-label': headline }, priceDetailButton(headline, 'total', { comparison: official, price_source: 'catalog' }, comparison)),
        el('p', { class: 'caption' }, priceDetailButton(`仅 ${official.rows} 个可比模型：官方参考 ¥${official.reference_cny} ｜ 本站折算 ¥${official.site_cny}${deduction(official)}`, 'total', { comparison: official, price_source: 'catalog' }, comparison)));
    } else if (comparison.scope === 'standard' && hasBasis) {
      details.push(el('p', { class: 'caption' }, '没有可与官方参考价完整比较的用量。'));
    }
    const custom = comparison.custom;
    if (comparison.scope === 'standard' && custom?.rows > 0 && amount(custom.site_cny) && amount(custom.reference_cny)) {
      details.push(el('p', { class: 'caption' }, priceDetailButton(`管理员补录 · 未核验为官方价：补录参考 ¥${custom.reference_cny} ｜ 本站折算 ¥${custom.site_cny}${deduction(custom)}（不计入官方比较）`, 'total', { comparison: custom, price_source: 'custom' }, comparison)));
    }
    if (comparison.excluded > 0) {
      const skipped = comparison.excluded_usage;
      const credits = comparison.scope === 'standard' && amount(skipped?.actual_cost) ? `，共扣 ${skipped.actual_cost} 额度` : '';
      const converted = credits && amount(skipped.site_cny) ? `，折合 ¥${skipped.site_cny}` : '';
      details.push(el('p', { class: 'caption' }, `${comparison.excluded} 个模型未计入比价${credits}${converted}。`));
    }
    overview.push(el('div', { class: 'card-body' }, details));
  }
  // The admin dashboard may return an ordered list without rank. Keep its order across pages;
  // this is a usage list, not the monthly reward ranking whose ranks are assigned by the portal API.
  const rows = kind === 'ranking' ? source.map((item, index) => ({ ...item, rank: item.rank ?? index + 1 })) : source.map(item => {
    const { official_standard, margin, invalid, price_source, ...usage } = item;
    return { ...usage, site_cny: item.comparison?.site_cny ?? null, reference_cny: item.comparison?.reference_cny ?? null,
      difference_cny: item.comparison?.difference_cny ?? null };
  });
  const columns = metricColumns(rows, kind).map(key => [key, METRIC_LABELS[key] || key]);
  const view = { page: 1, size: PAGE_SIZES[0] };
  const tbody = el('tbody'), summary = el('p', { class: 'table-pagination-summary' }), numbers = el('span', { class: 'table-page-numbers' });
  const pageSize = el('select', { 'aria-label': '每页条数' }, PAGE_SIZES.map(size => el('option', { value: size }, `${size} 条/页`)));
  const turn = page => { view.page = page; paint(); };
  // Chevron steps with spoken names, as in upstream Pagination.vue; text labels would not fit a phone beside the page numbers.
  const previous = el('button', { type: 'button', 'aria-label': '上一页', onclick: () => turn(view.page - 1) }, helperIcon('chevronRight', 'table-page-chevron table-page-chevron-previous'));
  const next = el('button', { type: 'button', 'aria-label': '下一页', onclick: () => turn(view.page + 1) }, helperIcon('chevronRight', 'table-page-chevron'));
  pageSize.addEventListener('change', () => { view.size = Number(pageSize.value); turn(1); });
  // Paging re-paints the rows on screen and the controls only; the table itself and its scroll position stay.
  function paint() {
    const total = rows.length, last = Math.max(1, Math.ceil(total / view.size));
    view.page = Math.min(Math.max(view.page, 1), last);
    const from = (view.page - 1) * view.size, slice = rows.slice(from, from + view.size);
    tbody.replaceChildren(...slice.map(item => {
      const medal = kind === 'ranking' && !item.tentative ? METRIC_TOP[item.rank - 1] : '';
      const c = item.comparison;
      const priced = kind === 'models' && c?.status === 'ok' && c.source === 'catalog'
        && [c.site_cny, c.reference_cny, c.difference_cny].every(v => (typeof v === 'number' || (typeof v === 'string' && v.trim() !== '')) && Number.isFinite(Number(v)));
      const tint = priced && Number(c.difference_cny) !== 0 ? (Number(c.difference_cny) < 0 ? 'price-cheaper' : 'price-dearer') : '';
      return el('tr', { class: medal || tint }, columns.map(([key], index) => metricCell(item, key, index === 0, comparison)));
    }));
    summary.replaceChildren('显示第 ', el('span', {}, from + 1), ' 到 ', el('span', {}, from + slice.length), ' 条，共 ', el('span', {}, total), ' 条');
    pageSize.value = String(view.size);
    previous.disabled = view.page === 1; next.disabled = view.page === last;
    const visible = pageNumbers(view.page, last);
    const refocus = numbers.contains(document.activeElement);
    numbers.replaceChildren(...visible.map(n => typeof n === 'number'
      ? el('button', { type: 'button', 'data-page': n, ...(n === view.page ? { 'aria-current': 'page' } : {}), onclick: () => turn(n) }, n)
      : el('span', { class: 'table-page-ellipsis' }, n)));
    if (refocus) numbers.querySelector('[aria-current="page"]')?.focus({ preventScroll: true });
  }
  paint();
  return [...overview, el('div', { class: 'table-wrap' }, el('table', { class: kind === 'ranking' ? 'table metric-ranking' : 'table' }, el('thead', {}, el('tr', {}, columns.map(([key, label], index) => el('th', { class: index ? undefined : 'sticky-col', title: Object.hasOwn(MONEY_TITLES, key) ? MONEY_TITLES[key] : undefined }, label)))), tbody)), ...captions,
    el('div', { class: 'table-pagination' }, el('div', { class: 'table-pagination-info' }, summary, el('label', { class: 'table-page-size' }, '每页条数', pageSize)),
      el('nav', { class: 'table-page-nav', 'aria-label': kind === 'ranking' ? '用户排名分页' : '模型统计分页' }, previous, numbers, next))];
}
const MAIL_HISTORY_KINDS = [
  ['all', '全部类型'],
  ['idle_reminder', '闲置提醒'],
  ['reminder_test', '测试提醒'],
  ['manual', '手工邮件'],
  ['fingerprint_alert', '指纹告警'],
];
function mailHistoryBadge(kind) {
  if (kind === 'fingerprint_alert') return pill('指纹告警', 'red');
  if (kind === 'idle_reminder') return pill('闲置提醒', 'amber');
  if (kind === 'reminder_test') return pill('测试提醒', 'blue');
  if (kind === 'manual_console' || kind === 'manual_native' || kind === 'manual') return pill('手工邮件');
  return pill(kind || '—');
}
function filterControl(select) {
  return el('div', { class: 'history-select' }, select, helperIcon('chevronRight'));
}
function mailHistoryCard(version) {
  const view = { page: 1, size: 20, kind: 'all', total: 0, maxId: null, rows: [], loading: true, error: '', seq: 0 };
  const subtitleText = el('span');
  const bodyWrap = el('div', { class: 'audit-body' }, el('div', { class: 'loading' }, el('span', { class: 'spinner' }), '正在读取邮件发送记录…'));
  const pagerWrap = el('div', { class: 'audit-pager' });
  const kindSelect = el('select', { class: 'input mail-history-filter', 'aria-label': '邮件类型' },
    MAIL_HISTORY_KINDS.map(([value, label]) => el('option', { value }, label)));
  const node = card('邮件发送记录', subtitleText, [bodyWrap, pagerWrap], filterControl(kindSelect));
  node.id = 'mail-history-card';
  const subtitleLine = node.querySelector('.card-header p');
  subtitleLine.hidden = true;
  async function showContent(item) {
    const content = el('div', { class: 'dialog-body' }, el('p', { role: 'status' }, '正在读取邮件内容…'));
    const controller = new AbortController();
    const close = () => editor.close();
    editor.replaceChildren(el('div', { class: 'dialog-header' }, el('h2', {}, '邮件内容'),
      button('✕', close, 'ghost', { 'aria-label': '关闭' })), content);
    editor.showModal();
    editor.addEventListener('close', () => { controller.abort(); content.remove(); }, { once: true });
    const current = () => editor.open && editor.contains(content) && version === generation;
    try {
      const mail = await api(`/mail-history/${item.id}`, 'GET', undefined, { signal: controller.signal });
      if (!current()) return;
      content.replaceChildren(el('p', { class: 'caption break-words' }, `${item.recipient} · ${fmtTime(item.at)}`),
        el('h3', { class: 'my-3 break-words font-semibold' }, mail.subject),
        el('div', { class: 'whitespace-pre-wrap break-words text-sm' }, mail.body));
    } catch (error) {
      if (current()) content.replaceChildren(notice(errorText(error), 'error'));
    }
  }
  async function deleteHistory(item, control) {
    if (control.disabled || !confirm(`确认删除邮件发送记录 #${item.id}？\n仅删除 Helper 中的记录和已留存的加密正文，无法恢复。不会撤回或重发邮件，也不影响用户标记、提醒台账和审计记录。`)) return;
    control.disabled = true;
    try {
      await api(`/mail-history/${item.id}`, 'DELETE');
      if (version !== generation || !node.isConnected) return;
      toast('邮件发送记录已删除');
      await loadPage(view.page, view.size);
    } catch (error) {
      if (version === generation) toast(errorText(error), true);
    } finally { control.disabled = false; }
  }
  function mailTable(rows) {
    return table(['时间', '用户', '类型', '规则 / 主题', '操作'], rows.map(item => row([
      fmtTime(item.at),
      nameCell(item.recipient || '—', item.username ? `${item.username} · #${item.user_id}` : item.user_id != null ? `#${item.user_id}` : ''),
      mailHistoryBadge(item.kind),
      el('div', { class: 'wrap' }, nameCell(item.subject || '—', item.rule_name || (item.kind === 'manual_native' ? '原站页内发送' : ''))),
      el('div', { class: 'button-group' },
        item.has_content ? button('查看内容', () => showContent(item), 'link') : el('span', { class: 'caption' }, '未留存正文'),
        button('删除', event => deleteHistory(item, event.currentTarget), 'link danger'))
    ])));
  }
  function paint() {
    const refocus = pagerWrap.contains(document.activeElement);
    subtitleText.textContent = view.error || view.loading || !view.total ? '' : `共 ${view.total} 条记录`;
    subtitleLine.hidden = !subtitleText.textContent;
    bodyWrap.replaceChildren(view.error
      ? el('div', { class: 'card-body' }, notice(`邮件发送记录读取失败：${view.error}`, 'error'), button('重试', () => loadPage(view.page, view.size), 'small'))
      : view.rows.length ? mailTable(view.rows) : empty('暂无邮件发送记录'));
    paintPager();
    if (refocus) pagerWrap.querySelector('[aria-current="page"]')?.focus({ preventScroll: true });
  }
  function paintPager() {
    pagerWrap.replaceChildren();
    if (view.error || view.loading || !view.total) return;
    const last = Math.max(1, Math.ceil(view.total / view.size));
    const current = Math.min(Math.max(1, view.page), last);
    const end = Math.min(current * view.size, view.total);
    const summary = el('p', { class: 'table-pagination-summary' }, '显示第 ', el('span', {}, (current - 1) * view.size + 1), ' 到 ', el('span', {}, end), ' 条，共 ', el('span', {}, view.total), ' 条');
    const sizeSelect = el('select', { 'aria-label': '每页条数' }, [10, 20, 50, 100].map(n => el('option', { value: n }, `${n} 条/页`)));
    sizeSelect.value = String(view.size);
    sizeSelect.addEventListener('change', () => loadPage(1, Number(sizeSelect.value)));
    const previous = el('button', { type: 'button', 'aria-label': '上一页', disabled: current === 1, onclick: () => loadPage(current - 1, view.size) }, helperIcon('chevronRight', 'table-page-chevron table-page-chevron-previous'));
    const next = el('button', { type: 'button', 'aria-label': '下一页', disabled: current === last, onclick: () => loadPage(current + 1, view.size) }, helperIcon('chevronRight', 'table-page-chevron'));
    const visible = pageNumbers(current, last);
    const numbers = el('span', { class: 'table-page-numbers' }, visible.map(n => typeof n === 'number'
      ? el('button', { type: 'button', 'data-page': n, ...(n === current ? { 'aria-current': 'page' } : {}), onclick: () => loadPage(n, view.size) }, n)
      : el('span', { class: 'table-page-ellipsis' }, n)));
    pagerWrap.replaceChildren(el('div', { class: 'table-pagination' },
      el('div', { class: 'table-pagination-info' }, summary, el('label', { class: 'table-page-size' }, '每页条数', sizeSelect)),
      el('nav', { class: 'table-page-nav', 'aria-label': '邮件记录分页' }, previous, numbers, next)));
  }
  async function loadPage(page, size, clamped = false) {
    const request = ++view.seq;
    // A delete can finish while a new filter or page is loading. Refresh the latest selection.
    view.page = page;
    view.size = size;
    bodyWrap.classList.add('is-loading');
    bodyWrap.setAttribute('aria-busy', 'true');
    pagerWrap.classList.add('is-loading');
    try {
      const anchor = page > 1 && view.maxId ? `&max_id=${view.maxId}` : '';
      const data = await api(`/mail-history?page=${page}&page_size=${size}&kind=${encodeURIComponent(view.kind)}${anchor}`);
      if (version !== generation || !authorized || request !== view.seq) return;
      view.loading = false;
      view.error = '';
      view.rows = Array.isArray(data?.items) ? data.items.filter(item => item && typeof item === 'object') : [];
      view.total = Number.isSafeInteger(data?.total) && data.total >= 0 ? data.total : view.rows.length;
      view.maxId = Number.isSafeInteger(data?.max_id) && data.max_id > 0 ? data.max_id : null;
      const last = Math.max(1, Math.ceil(view.total / view.size));
      if (!clamped && view.total > 0 && page > last) { await loadPage(last, size, true); return; }
      view.page = Math.min(Math.max(1, page), last);
      paint();
    } catch (error) {
      if (version !== generation) return;
      if (!authorized) { render(); return; }
      if (request !== view.seq) return;
      view.loading = false;
      view.error = errorText(error);
      view.rows = [];
      paint();
    } finally {
      if (request === view.seq) {
        bodyWrap.classList.remove('is-loading');
        bodyWrap.removeAttribute('aria-busy');
        pagerWrap.classList.remove('is-loading');
      }
    }
  }
  kindSelect.addEventListener('change', () => {
    view.kind = kindSelect.value;
    view.maxId = null;
    loadPage(1, view.size);
  });
  node.reload = () => loadPage(1, view.size);
  node.reload();
  return node;
}
async function schedulesPage() {
  const schedules = await api('/schedules');
  const scheduleRows = schedules.map(s => row([
    nameCell(s.name, `规则 #${s.id}`),
    el('span', { class: 'code' }, `${s.start} → ${s.end}${s.end < s.start ? '（次日）' : ''}`),
    s.timezone,
    el('span', { class: 'tiny' }, (s.weekdays || []).map(n => dayNames[n]).join(' / ')),
    `${(s.account_ids || []).length} 个账号`,
    switcher(s.enabled, async enabled => {
      await api(`/schedules/${s.id}`, 'PUT', { name: s.name, account_ids: s.account_ids, start: s.start, end: s.end, timezone: s.timezone, weekdays: s.weekdays, enabled });
      toast(enabled ? '规则已启用' : '规则已暂停');
    }, s.enabled ? '已启用' : '已暂停'),
    el('div', { class: 'button-group' },
      button('编辑', () => editSchedule(s), 'link'),
      button('删除', () => { if (confirm(`删除「${s.name}」？删除后停止管理这些账号，保留账号当前调度状态。`)) run(() => api(`/schedules/${s.id}`, 'DELETE'), '规则已删除', 'schedules'); }, 'link danger'))
  ]));
  return [el('section', { id: 'rules-schedules', class: 'rules-section' },
    card('启停时段规则', `共 ${scheduleRows.length} 条规则 · 同一账号仅可由一条启用计划管理`, scheduleRows.length
      ? table(['规则', '调度窗口', '时区', '开启日期', '管理范围', '启用状态', '操作'], scheduleRows)
      : empty('还没有启停时段规则'), button('＋  新建调度', () => editSchedule(), 'primary')))];
}
const exchangePath = '/subscription-exchange';
function exchangeOffer(offer, groups, remove) {
  const limit = amount => amount == null ? '—' : `$${amount}`;
  const selected = groups.some(group => group.id === offer.group_id);
  const group = el('select', { name: 'group_id', required: true },
    el('option', { value: '' }, !selected && offer.group_id ? `${offer.group_name || `分组 #${offer.group_id}`}（已失效，请重新选择）` : '请选择订阅分组'),
    groups.map(g => el('option', { value: g.id, selected: g.id === offer.group_id },
      `${g.group_name || g.name} · ${g.platform || '—'} · 日 ${limit(g.daily_limit_usd)} / 周 ${limit(g.weekly_limit_usd)} / 月 ${limit(g.monthly_limit_usd)}`)));
  const title = input('title', offer.title, 'text', { maxlength: 80, placeholder: '默认使用分组名称' });
  const days = input('validity_days', offer.validity_days ?? 30, 'number', { required: true, min: 1, max: 3650 });
  const price = input('price', offer.price, 'number', { required: true, min: .000001, max: 1000000, step: .000001, placeholder: '请输入金额' });
  const description = input('description', offer.description, 'text', { maxlength: 240, placeholder: '默认使用分组说明' });
  const enabled = input('enabled', 'yes', 'checkbox', { checked: offer.enabled ?? true });
  const item = el('fieldset', { class: 'exchange-offer', 'aria-label': '兑换套餐' },
    field('订阅分组', group), field('自定义标题（选填）', title), field('有效期（天）', days), field('扣款金额（USD）', price),
    field('套餐说明（选填）', description), el('div', { class: 'button-group' },
      el('label', { class: 'check-row' }, enabled, '启用套餐'), button('删除', () => remove(item), 'link danger')));
  // The admin read model also carries upstream metadata; PUT accepts only the offer fields.
  item.valueOfOffer = () => ({ id: offer.id, group_id: Number(group.value), title: title.value.trim(),
    validity_days: Number(days.value), price: price.value, description: description.value.trim(), enabled: enabled.checked });
  return item;
}
function exchangeForm(settings, saved) {
  const groups = settings.groups.filter(g => g.subscription_type === 'subscription' && g.status === 'active');
  const enabled = input('enabled', 'yes', 'checkbox', { checked: settings.enabled });
  const offers = el('div');
  const add = button('＋ 新增套餐', () => appendOffer({}).querySelector('select').focus());
  const submit = el('button', { class: 'button primary', type: 'submit' }, '保存套餐配置');
  const feedback = el('div', { class: 'form-error', role: 'alert' });
  const controls = el('fieldset', { class: 'exchange-fields' },
    el('label', { class: 'check-row' }, enabled, '启用自助余额兑换订阅'),
    el('p', { class: 'caption' }, '启用的套餐面向所有已登录用户开放购买，包括专属订阅组。仅供指定用户使用的套餐请勿启用。'),
    !groups.length ? notice('没有启用中的订阅分组，请先在原站设置。', 'warning') : null,
    offers, el('div', { class: 'button-group' }, add, submit));
  function updateLimit() { add.disabled = !groups.length || offers.childElementCount >= 32; }
  function appendOffer(offer) {
    const item = exchangeOffer(offer, groups, node => { node.remove(); updateLimit(); });
    offers.append(item); updateLimit();
    return item;
  }
  settings.offers.forEach(appendOffer);
  updateLimit();
  const form = el('form', {}, controls, feedback);
  const draft = () => ({ enabled: enabled.checked, offers: Array.from(offers.children, item => item.valueOfOffer()) });
  const initial = JSON.stringify(draft());
  form.canLeave = () => !controls.disabled && (JSON.stringify(draft()) === initial || confirm('「余额兑换订阅」有未保存的套餐配置，确认放弃并离开？'));
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (controls.disabled) return;
    feedback.textContent = '';
    controls.disabled = true;
    try {
      const data = await api(exchangePath, 'PUT', draft());
      if (form.isConnected) { saved(data); toast('套餐配置已保存'); }
    } catch (error) { feedback.textContent = errorText(error); }
    finally { controls.disabled = false; }
  });
  return form;
}
const exchangeActions = {
  retry_grant: ['复用原码补发', '将使用原兑换码补发订阅，不会再次扣款。'],
  retry_revoke_and_grant: ['重试重置并补发', '如原订阅仍生效，将重置该订阅并使用原兑换码补发，不会再次扣款。'],
  restore_old: ['恢复原订阅（手工退余额）', '只恢复原订阅，不会自动退款。请在原站核实并手工退还余额。'],
  mark_resolved: ['标记已人工核对', '仅结束核对，不会补发、恢复订阅或退还余额。请先确认原站余额和订阅均已处理。']
};
function exchangeOrders(orders, reconcile) {
  if (!orders.length) return el('p', { class: 'caption px-6 pb-4' }, '暂无兑换记录');
  const statuses = { needs_review: ['待人工核对', 'amber'], done: ['已完成', 'green'], resolved: ['已人工核对', 'green'],
    restored: ['已恢复原订阅', 'blue'], failed: ['失败', 'red'], deducting: ['扣款中', 'blue'], revoking: ['重置中', 'blue'],
    granting: ['发放中', 'blue'], restoring: ['恢复中', 'blue'] };
  const stages = { deduct_uncertain: '扣款结果不确定', deduct_rejected: '扣款被拒绝', revoke_failed: '重置失败', grant_failed: '发放未确认',
    revoked_grant_failed: '已重置，发放未确认', restore_failed: '恢复未确认' };
  return table(['订单号', '用户', '分组 / 天数', '扣款 USD', '是否重置', '状态 / 阶段', '时间', '操作'], orders.map(order => {
    const actions = order.status === 'needs_review' ? (order.available_actions || []).filter(key => Object.hasOwn(exchangeActions, key)) : [];
    const stage = stages[order.stage];
    const status = el('div', {}, pill(...(statuses[order.status] || [order.status])),
      stage ? el('span', { class: 'secondary' }, stage) : null,
      order.reconcile_note ? el('span', { class: 'secondary wrap' }, order.reconcile_note) : null);
    return row([el('span', { class: 'code' }, order.order_id), `用户 #${order.user_id}`,
      nameCell(order.group_name || `分组 #${order.group_id}`, `${order.validity_days} 天`), `$${order.price}`, order.will_reset ? '是' : '否',
      status, fmtTime(order.completed_at || order.created_at), actions.length ? el('div', { class: 'exchange-actions' },
        actions.map(key => button(exchangeActions[key][0], () => reconcile(order, key), 'link'))) : '—']);
  }));
}
function subscriptionExchangePage() {
  const version = generation;
  const settings = el('div', {}, '正在读取套餐…');
  const history = el('fieldset', { class: 'exchange-orders' }, '正在读取兑换记录…');
  const feedback = el('div', { role: 'alert', class: 'px-6' });
  const node = card('余额兑换订阅', '在官方 /redeem 页面「兑换」按钮下方显示自助兑换入口，用户可用钱包余额新购或重置同组订阅', [
    el('div', { class: 'card-body' }, !state.status?.native_ui ? notice('该入口依赖页内增强注入（HELPER_NATIVE_UI=true 且 Nginx 开启注入），当前未开启原生注入时 /redeem 页面不会显示此按钮。', 'warning') : null, settings),
    el('h3', { class: 'exchange-history-title' }, '兑换与核对记录'), feedback, history]);
  node.id = 'schedules-subscription-exchange';
  const current = () => generation === version && authorized && node.isConnected;
  node.canLeave = () => !history.disabled && $('form', settings)?.canLeave() !== false;
  // The local order log remains usable if the upstream group directory is unavailable.
  async function load(target, path, paint) {
    try {
      const data = await api(path);
      if (current()) paint(data);
    } catch (error) {
      if (current()) target.replaceChildren(el('div', { class: 'button-group' }, notice(errorText(error), 'error'),
        button('重试', () => load(target, path, paint), 'small')));
    }
  }
  function showSettings(data) { settings.replaceChildren(exchangeForm(data, showSettings)); }
  const loadOrders = () => load(history, `${exchangePath}/orders`, data => history.replaceChildren(exchangeOrders(data.orders, reconcile)));
  function reconcile(order, action) {
    const [title, warning] = exchangeActions[action];
    const verify = order.stage === 'deduct_uncertain' && action !== 'mark_resolved';
    modal(title, [
      el('p', { class: 'code' }, `订单 ${order.order_id}`),
      el('p', { class: 'mb-4 text-sm break-words' }, `用户 #${order.user_id} · ${order.group_name || `分组 #${order.group_id}`} · ${order.validity_days} 天 · $${order.price}`),
      notice(warning, 'warning'), field('核对备注（选填）', input('note', '', 'text', { maxlength: 200 })),
      verify ? el('label', { class: 'check-row' }, input('confirm_deducted', 'yes', 'checkbox', { required: true }), '我已在原站用户余额历史中核实该笔扣款已发生') : null
    ], async form => {
      const data = new FormData(form);
      const payload = { action, note: data.get('note').trim() };
      if (verify) payload.confirm_deducted = data.has('confirm_deducted');
      history.disabled = true;
      feedback.replaceChildren();
      try {
        await api(`${exchangePath}/orders/${encodeURIComponent(order.order_id)}/reconcile`, 'POST', payload);
        if (current()) toast(action === 'restore_old' ? '原订阅已恢复，请在原站手工退还余额' : '兑换订单已处理');
      } catch (error) {
        if (current()) feedback.replaceChildren(notice(`订单 ${order.order_id} 处理未确认：${errorText(error)}。请先核对订单和原站记录，勿重复提交。`, 'error'));
      } finally {
        // Even a failed grant may change the stage. Re-read allowed actions, never replay a write.
        history.disabled = false;
        if (current()) {
          history.replaceChildren('正在读取兑换记录…');
          loadOrders();
        }
      }
    }, '确认处理', false);
  }
  load(settings, exchangePath, showSettings);
  loadOrders();
  return [node];
}
async function mailPage() {
  const version = generation;
  const body = el('div', { class: 'card-body mail-settings' }, mailNotice());
  const panel = card('可复用邮件模板', '在用户列表发信时，可直接套用模板并标注用户行。', body);
  const content = [el('section', { id: 'rules-users', class: 'rules-section' }, panel)];
  let templates;
  try { templates = await api('/email-templates'); }
  catch (error) { body.append(notice(`邮件模板读取失败：${errorText(error)}`, 'error')); return content; }
  if (version !== generation) return [];
  body.append(el('div', { class: 'mail-templates-heading' }, el('h3', {}, `邮件模板（${templates.length}）`),
    button('＋  新建邮件模板', () => editEmailTemplate(), 'primary small')),
    templates.length ? el('ul', { class: 'mail-templates', role: 'list' }, templates.map(templateItem)) : empty('还没有自定义邮件模板'));
  return content;
}
function templateItem(t) {
  const color = t.color || 'gray';
  const reset = () => {
    if (confirm(`恢复「${t.name}」的内置名称、主题、正文和标注颜色？`)) run(() => api(`/email-templates/${t.id}/reset`, 'POST'), '已恢复内置邮件模板', 'rules');
  };
  const remove = () => {
    if (confirm(`确认删除邮件模板「${t.name}」？`)) run(() => api(`/email-templates/${t.id}`, 'DELETE'), '邮件模板已删除', 'rules');
  };
  return el('li', { class: 'mail-template' },
    el('div', { class: 'mail-template-head' },
      el('div', { class: 'button-group' }, el('h3', {}, t.name), t.builtin ? pill('内置', 'blue') : el('span', { class: 'caption' }, `模板 #${t.id}`),
        el('span', { class: 'caption' }, swatch(color), el('span', { class: 'sr-only' }, '标注颜色：'), el('span', {}, tones[color]))),
      el('div', { class: 'button-group' }, button('编辑', () => editEmailTemplate(t), 'link'),
        t.builtin ? button('恢复默认', reset, 'link') : button('删除', remove, 'link danger'))),
    el('div', { class: 'mail-template-copy' }, el('span', { class: 'sr-only' }, '默认主题：'), t.subject,
      el('div', { class: 'template-preview' }, el('span', { class: 'sr-only' }, '正文预览：'), t.body)));
}
function remindersCard(rules) {
  const ruleRows = rules.map(r => row([
    nameCell(r.name, r.subject),
    pill(`超过 ${r.days} 天未使用`, 'blue'),
    r.disable_after_email ? '发送邮件 → 禁用用户' : '仅发送提醒邮件',
    switcher(r.enabled, async enabled => {
      if (enabled && !confirm('确认启用？规则将自动发送邮件并执行配置的状态变更。')) throw new Error('已取消操作');
      await api(`/rules/${r.id}`, 'PUT', { name: r.name, days: r.days, subject: r.subject, body: r.body, disable_after_email: r.disable_after_email, enabled });
      r.enabled = enabled; toast(enabled ? '规则已启用' : '规则已暂停');
    }, r.enabled ? '已启用' : '已暂停'),
    el('div', { class: 'button-group' },
      button('编辑', () => editRule(r), 'link'), button('测试邮件', () => reminderTestDialog({ rule: r }), 'link'),
      button('删除', () => { if (confirm(`确认删除规则「${r.name}」？`)) run(() => api(`/rules/${r.id}`, 'DELETE'), '规则已删除', 'automations'); }, 'link danger'))
  ]));
  return card('闲置用户提醒规则', `共 ${ruleRows.length} 条规则`, ruleRows.length
    ? table(['规则', '触发条件', '执行动作', '启用状态', '操作'], ruleRows)
    : empty('还没有闲置提醒规则'), button('＋  新建提醒规则', () => editRule(), 'primary'));
}
async function automationsPage() {
  const version = generation;
  const [automations, reminders] = await Promise.allSettled([api('/automations'), api('/rules')]);
  if (version !== generation) return [];
  state.rules = reminders.value || [];
  const panels = [reminders.status === 'rejected' ? notice(`闲置提醒读取失败：${errorText(reminders.reason)}`, 'error') : remindersCard(state.rules)];
  if (automations.status === 'rejected') return [...panels, notice(`自动化规则读取失败：${errorText(automations.reason)}`, 'error')];
  const claimNotice = el('div', { class: 'card-body', hidden: true, role: 'status' });
  async function checkClaimEntry() {
    const enabled = () => automations.value.some(item => item.type === 'monthly_rewards' && item.enabled);
    claimNotice.hidden = true;
    if (!enabled() || state.status?.native_ui) return;
    try {
      const modules = await api('/modules');
      if (version !== generation || !enabled()) return;
      state.modules = modules;
      if (state.modules.ranking && state.modules.visibility?.ranking !== 'admin') return;
      claimNotice.replaceChildren(notice('注意：月度奖励改为 7 天内用户点击领取；当前普通用户无法访问「用户用量排名」且未开启页内注入，请启用排名菜单并设为「用户端」，否则普通用户将无法领奖并在 7 天后过期。', 'warning'));
    } catch (error) {
      if (version !== generation || !enabled()) return;
      claimNotice.replaceChildren(notice(`无法核对领奖入口，请确认「用户用量排名」已在用户端启用：${errorText(error)}`, 'warning'));
    }
    claimNotice.hidden = false;
  }
  checkClaimEntry();
  const autoRows = automations.value.map(item => row([
    // A rule named exactly after its type (the default name of the balance rule) shows that text once.
    nameCell(item.name, item.name !== (automationTypes[item.type] || item.type) ? automationTypes[item.type] || item.type : ''),
    item.type === 'balance_below_usage'
      ? el('span', { class: 'inline-flex items-center gap-1.5' }, '余额 < 今日总消耗（含订阅） → ', swatch(item.color || 'green'), tones[item.color] || tones.green)
      : nameCell((item.rewards || []).map(t => `第 ${t.rank} 名 $${t.amount}`).join(' / '),
        `7天点击领取${item.economical_enabled === true ? ' · 含最省用户奖' : ''}`),
    pill(automationScope(item), 'blue'),
    item.type === 'balance_below_usage' ? '跟随原站' : item.timezone,
    switcher(item.enabled, async enabled => {
      if (enabled && !confirm(`确认启用「${item.name}」？作用范围：${automationScope(item)}。`)) throw new Error('已取消操作');
      await api(`/automations/${item.id}`, 'PUT', automationPayload(item, enabled));
      if (version !== generation) return;
      item.enabled = enabled;
      if (item.type === 'monthly_rewards') checkClaimEntry();
      toast(enabled ? '规则已启用' : '规则已暂停');
    }, item.enabled ? '已启用' : '已暂停'),
    el('div', { class: 'button-group' },
      button('预览 / 执行', event => previewAutomation(item, event.currentTarget), 'link'),
      button('编辑', () => editAutomation(item), 'link'),
      button('删除', () => { if (confirm(`确认删除「${item.name}」？已冻结的结算记录会保留。`)) run(() => api(`/automations/${item.id}`, 'DELETE'), '规则已删除', 'automations'); }, 'link danger'))
  ]));
  const actions = el('div', { class: 'button-group' },
    el('a', { href: '#settlements', class: 'button ghost' }, '结算记录'),
    button('＋  新建自动化', () => editAutomation(), 'primary'));
  return [...panels, el('section', { id: 'rules-automations', class: 'rules-section' },
    card('余额标色与月度奖励', `共 ${autoRows.length} 条规则`, [claimNotice, autoRows.length
      ? table(['规则', '触发条件 / 奖励', '作用范围', '时区', '启用状态', '操作'], autoRows)
      : empty('还没有自动化规则')], actions))];
}
function analyticsPage() {
  const gallery = el('div');
  pageController = helperGalleryAdmin(gallery, { request: api });
  const add = gallery.querySelector('#gallery-configs .card-header > button');
  if (add) {
    const actions = el('div', { class: 'button-group' }, el('a', { href: '#fingerprints', class: 'button small' }, '指纹检测'));
    add.replaceWith(actions);
    actions.append(add);
  }
  return [gallery];
}
function mailStatusLine(configured, source, problemText) {
  const caption = problemText || ({ upstream: '跟随 sub2api 的 SMTP 设置', legacy: '使用 Helper 环境变量' }[source] || '请确认邮件设置');
  return el('span', { class: 'wrap' }, configured ? pill('已配置', 'green') : pill('未配置', 'amber'), ' ', el('span', { class: 'tiny muted' }, caption));
}
function smtpForm(settings) {
  const summary = el('div');
  const secret = input('password', '', 'password', { autocomplete: 'new-password', spellcheck: 'false' });
  const submit = el('button', { type: 'submit', class: 'button primary' }, '保存并测试连接');
  const feedback = el('p', { class: 'tiny muted', role: 'status' });
  const clear = button('清除', () => perform(true));
  const form = el('form', { method: 'post', class: 'mt-4 max-w-md' }, field('SMTP 密码', secret), el('div', { class: 'button-group' }, submit, clear));
  function update(value) {
    settings = value;
    if (form.isConnected) {
      state.status.mail_configured = value.configured;
      state.status.mail_problem_text = value.problem_text;
      const body = $('#rules-users .mail-settings');
      body?.querySelector('.mail-setup')?.remove();
      if (body && !value.configured) body.prepend(mailNotice());
    }
    const line = mailStatusLine(value.configured, value.source, value.problem_text);
    summary.replaceChildren(line);
    clear.hidden = !value.password_saved;
    secret.placeholder = value.password_saved ? '已保存，留空保持不变' : '输入 sub2api 后台使用的 SMTP 密码';
  }
  async function perform(remove) {
    if (submit.disabled) return;
    submit.disabled = clear.disabled = secret.disabled = true;
    feedback.textContent = '';
    try {
      if (remove) {
        await api('/smtp-settings', 'DELETE');
        secret.value = '';
        if (form.isConnected) update(await api('/smtp-settings')); // A legacy source may still apply.
        return;
      }
      // A typed password is saved first; an empty one only tests what is configured now
      // (a saved secret, the legacy variables or a server that needs no login).
      if (secret.value) {
        const saved = await api('/smtp-settings', 'PUT', { password: secret.value });
        secret.value = '';
        if (form.isConnected) update(saved);
      }
      if (!form.isConnected) return;
      const result = await api('/smtp-settings/test', 'POST');
      feedback.textContent = result.ok ? '连接成功' : result.problem_text || result.detail || '连接失败';
    } catch (error) { feedback.textContent = errorText(error); }
    finally { submit.disabled = clear.disabled = secret.disabled = false; }
  }
  form.addEventListener('submit', event => { event.preventDefault(); perform(false); });
  update(settings);
  form.canLeave = () => !submit.disabled && (!secret.value || confirm('放弃尚未保存的邮件服务密码？'));
  return [summary, form, feedback];
}
// The audit log pages in place: turning a page re-reads only the audit endpoint and repaints only
// this card. A server that answers
// without pagination (a bare array) is sliced in memory instead.
function auditCard(initialData, initialErr) {
  const view = { page: 1, size: 20, total: 0, maxId: null, rows: [], clientRows: null, error: initialErr || '', seq: 0, failedPage: 1, failedSize: 20, archived: false, archiving: false };
  const subtitleText = el('span');
  const bodyWrap = el('div', { class: 'audit-body' });
  const pagerWrap = el('div', { class: 'audit-pager' });
  // The scope switch and the archive action exist only for the paginated contract; a legacy
  // server answering a bare array hides them, because there is no snapshot head to confirm on.
  const viewSelect = el('select', { class: 'input mail-history-filter', 'aria-label': '记录范围', onchange: () => switchView(viewSelect.value === 'archived') },
    el('option', { value: 'current' }, '当前'), el('option', { value: 'archived' }, '已归档'));
  const archiveButton = button('归档当前记录', () => archive(), 'small');
  const controls = el('div', { class: 'flex items-center gap-2' }, filterControl(viewSelect), archiveButton);
  const node = card('执行记录', subtitleText, [bodyWrap, pagerWrap], controls);
  const subtitleLine = node.querySelector('.card-header p');
  function acceptShape(data) {
    if (Array.isArray(data)) { view.clientRows = data; view.total = data.length; view.maxId = null; return; }
    if (data && Array.isArray(data.items)) {
      if (Number.isSafeInteger(data.total) && data.total >= 0) {
        view.clientRows = null;
        view.rows = data.items.filter(item => item && typeof item === 'object');
        view.total = data.total;
        view.maxId = Number.isSafeInteger(data.max_id) && data.max_id > 0 ? data.max_id : null;
      } else {
        view.clientRows = data.items;
        view.total = data.items.length;
        view.maxId = null;
      }
      return;
    }
    view.clientRows = [];
    view.total = 0;
    view.maxId = null;
  }
  function auditTable(rows) {
    return table(['时间', '动作', '对象', '结果', '详情'], rows.map(a => row([
      fmtTime(a.created_at || a.time || a.timestamp || a.at),
      a.action || a.kind || a.event || '—',
      a.target || a.target_id || a.entity_id || '—',
      pill(a.ok === false || a.success === false || a.status === 'error' || a.status === 'failed' ? '失败' : a.status === 'ok' || a.status === 'success' ? '成功' : a.status || '成功', a.ok === false || a.success === false || a.status === 'error' || a.status === 'failed' ? 'red' : 'green'),
      el('div', { class: 'code' }, typeof (a.detail || a.message || a.data) === 'object' ? JSON.stringify(a.detail || a.message || a.data) : a.detail || a.message || a.data || '—')
    ])));
  }
  function paint() {
    const refocus = pagerWrap.contains(document.activeElement);
    let rows;
    if (view.clientRows !== null) {
      const last = Math.max(1, Math.ceil(view.total / view.size));
      if (view.page > last) view.page = last;
      rows = view.clientRows.slice((view.page - 1) * view.size, view.page * view.size);
    } else rows = view.rows;
    subtitleText.textContent = view.error || !view.total ? '' : view.archived ? `共 ${view.total} 条已归档记录` : `共 ${view.total} 条记录`;
    subtitleLine.hidden = !subtitleText.textContent;
    controls.hidden = view.clientRows !== null;
    viewSelect.value = view.archived ? 'archived' : 'current';
    archiveButton.hidden = view.archived;
    archiveButton.disabled = view.archiving || Boolean(view.error) || !view.maxId || !view.total;
    bodyWrap.replaceChildren(view.error
      ? el('div', { class: 'card-body' }, notice(`执行记录读取失败：${view.error}`, 'error'), button('重试', () => loadPage(view.failedPage, view.failedSize), 'small'))
      : rows.length ? auditTable(rows) : empty(view.archived ? '暂无已归档记录' : '暂无执行记录'));
    paintPager();
    if (refocus) pagerWrap.querySelector('[aria-current="page"]')?.focus({ preventScroll: true });
  }
  function paintPager() {
    pagerWrap.replaceChildren();
    if (view.error || !view.total) return;
    const last = Math.max(1, Math.ceil(view.total / view.size));
    const current = Math.min(Math.max(1, view.page), last);
    const end = Math.min(current * view.size, view.total);
    const summary = el('p', { class: 'table-pagination-summary' }, '显示第 ', el('span', {}, (current - 1) * view.size + 1), ' 到 ', el('span', {}, end), ' 条，共 ', el('span', {}, view.total), ' 条');
    const sizeSelect = el('select', { 'aria-label': '每页条数' }, [10, 20, 50, 100].map(n => el('option', { value: n }, `${n} 条/页`)));
    sizeSelect.value = String(view.size);
    sizeSelect.addEventListener('change', () => turn(1, Number(sizeSelect.value)));
    const previous = el('button', { type: 'button', 'aria-label': '上一页', disabled: current === 1, onclick: () => turn(current - 1) }, helperIcon('chevronRight', 'table-page-chevron table-page-chevron-previous'));
    const next = el('button', { type: 'button', 'aria-label': '下一页', disabled: current === last, onclick: () => turn(current + 1) }, helperIcon('chevronRight', 'table-page-chevron'));
    // Same window as upstream Pagination.vue: first, …, current ± 2, …, last.
    const visible = pageNumbers(current, last);
    const numbers = el('span', { class: 'table-page-numbers' }, visible.map(n => typeof n === 'number'
      ? el('button', { type: 'button', 'data-page': n, ...(n === current ? { 'aria-current': 'page' } : {}), onclick: () => turn(n) }, n)
      : el('span', { class: 'table-page-ellipsis' }, n)));
    pagerWrap.replaceChildren(el('div', { class: 'table-pagination' },
      el('div', { class: 'table-pagination-info' }, summary, el('label', { class: 'table-page-size' }, '每页条数', sizeSelect)),
      el('nav', { class: 'table-page-nav', 'aria-label': '分页' }, previous, numbers, next)));
  }
  function turn(page, size = view.size) {
    view.size = size;
    if (view.clientRows !== null) { view.page = page; paint(); return; }
    loadPage(page, size);
  }
  async function loadPage(page, size, clamped = false) {
    const request = ++view.seq;
    view.size = size;
    view.failedPage = page;
    view.failedSize = size;
    bodyWrap.classList.add('is-loading');
    bodyWrap.setAttribute('aria-busy', 'true');
    pagerWrap.classList.add('is-loading');
    try {
      // Pages beyond page 1 anchor to the snapshot head id so concurrent inserts never duplicate rows;
      // page 1 (or a page-size reset) reads fresh from the latest head.
      const anchor = page > 1 && view.maxId ? `&max_id=${view.maxId}` : '';
      const scope = view.archived ? '&archived=true' : '';
      const data = await api(`/audit?page=${page}&page_size=${size}${anchor}${scope}`);
      if (request !== view.seq || !node.isConnected) return;
      view.error = '';
      acceptShape(data);
      if (view.clientRows === null) {
        const last = Math.max(1, Math.ceil(view.total / view.size));
        if (!clamped && view.total > 0 && page > last) { await loadPage(last, size, true); return; }
        view.page = Math.min(Math.max(1, page), last);
      } else view.page = page;
      paint();
    } catch (error) {
      if (request !== view.seq || !node.isConnected) return;
      // A failed turn is stated inside this card with an in-place retry: the pager hides (so a
      // changed page size never lingers beside stale rows) and nothing else re-renders.
      view.error = errorText(error);
      view.clientRows = null;
      view.rows = [];
      paint();
    } finally {
      if (request === view.seq && node.isConnected) {
        bodyWrap.classList.remove('is-loading');
        bodyWrap.removeAttribute('aria-busy');
        pagerWrap.classList.remove('is-loading');
      }
    }
  }
  // Switching the scope restarts pagination and the snapshot from page 1 of the other view;
  // only this card repaints, so the neighbouring SMTP draft is never at risk.
  function switchView(archived) {
    if (archived === view.archived) return;
    view.archived = archived;
    view.page = 1;
    view.maxId = null;
    view.total = 0;
    view.rows = [];
    paint();
    loadPage(1, view.size);
  }
  // The dialog quotes the server's exact counts for the snapshot this card is already anchored
  // on, and the POST repeats them: the server re-checks all of it inside the transaction, so a
  // count that changed mid-confirmation fails safe instead of archiving a different range.
  async function archive() {
    if (view.archiving || view.archived || view.error || !view.maxId || !view.total) return;
    const snapshot = view.maxId;
    const seqAtStart = view.seq;
    // A page turn, a scope switch or leaving the page while the preview is in flight discards it:
    // the dialog must never quote counts for a snapshot the card no longer shows.
    const unchanged = () => node.isConnected && view.seq === seqAtStart && view.maxId === snapshot && !view.archived;
    view.archiving = true;
    archiveButton.disabled = true;
    try {
      const preview = await api(`/audit/archive/preview?max_id=${snapshot}`);
      if (!unchanged()) return;
      if (preview.stale) {
        toast('记录快照已过期，已刷新执行记录，请重新确认', true);
        await loadPage(1, view.size);
        return;
      }
      // A non-empty current view always holds its own snapshot head, so zero pending means another
      // administrator archived this range while the dialog was being prepared: nothing to confirm.
      if (!preview.pending) {
        toast('这些记录已在归档范围内，已刷新执行记录');
        await loadPage(1, view.size);
        return;
      }
      const retention = Number.isSafeInteger(preview.retention) && preview.retention > 0 ? preview.retention : 10000;
      const wording = `确认归档当前执行记录？\n范围：本实例全部记录中截至当前已读取快照的 ${preview.pending} 条（含失败 ${preview.failed} 条、警告 ${preview.warning} 条）。\n归档不删除任何记录、不释放磁盘空间，仍遵循约 ${retention} 条的滚动保留，不是永久备份；归档后可在「已归档」中查看。确认期间新产生的记录保留在「当前」。`;
      if (!confirm(wording)) return;
      if (!unchanged()) return;
      const result = await api('/audit/archive', 'POST', { max_id: snapshot, pending: preview.pending, failed: preview.failed, warning: preview.warning });
      toast(result.newly_archived ? `已归档 ${result.newly_archived} 条执行记录` : '这些记录此前已归档');
      await loadPage(1, view.size);
    } catch (error) {
      toast(errorText(error), true);
      // A conflict means the table moved under this snapshot: repaint the card so a retry
      // confirms fresh counts instead of repeating the stale ones.
      if (error.status === 409 && node.isConnected) loadPage(1, view.size);
    } finally {
      view.archiving = false;
      if (node.isConnected) paint();
    }
  }
  if (!initialErr) acceptShape(initialData ?? []);
  paint();
  return node;
}
async function systemPage() {
  const version = generation;
  const accountCount = el('span', {}, '…'), activeCount = el('span', {}, '…');
  // Account pagination can be slow; it feeds only these two counters, never the other panels.
  api('/accounts').then(accounts => {
    if (version !== generation || !authorized) return;
    accountCount.textContent = accounts.length;
    activeCount.textContent = accounts.filter(account => account.schedulable).length;
  }).catch(() => {
    accountCount.textContent = activeCount.textContent = '—';
    if (version === generation && !authorized) disconnected();
  });
  const [schedules, rules, automations] = await Promise.allSettled(
    ['/schedules', '/rules', '/automations'].map(path => api(path)));
  if (version !== generation || !authorized) return [];
  const count = result => result.status === 'fulfilled' ? result.value.filter(r => r.enabled).length : null;
  const stats = [
    ['管理账号', accountCount, 'database'], ['调度中', activeCount, 'play'],
    ['启停时段规则', count(schedules) ?? '—', 'clock'],
    ['自动化与提醒', rules.status === 'fulfilled' && automations.status === 'fulfilled' ? count(rules) + count(automations) : '—', 'cog']
  ];
  const runtimeMail = el('span', {}, mailStatusLine(state.status.mail_configured, state.status.mail_source, state.status.mail_problem_text));
  const details = [
    ['服务地址', state.status.upstream_url || '—'],
    ['默认时区', state.status.timezone || 'Asia/Shanghai'],
    ['邮件服务', runtimeMail],
    ['外链域名', state.status.public_url || '尚未配置（请到功能与菜单 → 菜单访问地址填写）'],
    ['版本', state.status.version || '—'],
    ['调度引擎', state.status.engine?.running ? pill('运行中', 'green') : pill('等待启动', 'amber')]
  ];
  return [
    el('section', { class: 'stats-grid' }, stats.map(([label, value, icon]) => el('div', { class: 'stat-card' },
      el('div', { class: 'stat-icon' }, helperIcon(icon)),
      el('div', {}, el('div', { class: 'stat-label' }, label), el('div', { class: 'stat-value' }, value))))),
    card('运行状态', '', el('div', { class: 'card-body' }, el('dl', { class: 'detail-grid' }, details.map(([k, v]) => el('div', { class: 'detail-item' }, el('dt', {}, k), el('dd', {}, v)))))),
  ];
}
function latencyPage() {
  const version = generation;
  return [helperModelLatency.panel(api, () => version === generation && authorized)];
}
async function smtpPage() {
  const settings = await api('/smtp-settings');
  return [el('section', { id: 'system-mail', class: 'rules-section' },
    card('邮件服务', '核对 SMTP 来源和密码，测试连接不会发送邮件。', el('div', { class: 'card-body' }, smtpForm(settings))))];
}
async function compatibilityPage() {
  const version = generation;
  const [audit, compatibility] = await Promise.allSettled([api('/audit?page=1&page_size=20'), api('/compatibility')]);
  if (version !== generation) return [];
  const auditData = audit.value, auditErr = audit.status === 'rejected' ? errorText(audit.reason) : '';
  const compatData = compatibility.value, compatErr = compatibility.status === 'rejected' ? errorText(compatibility.reason) : '';
  const policyEnabled = () => typeof compatData?.skip_automatic === 'boolean';
  const policy = switcher(compatData?.skip_automatic === true, async value => {
    const result = await api('/compatibility/update-policy', 'PUT', { skip_automatic: value });
    if (result?.skip_automatic !== value) throw new Error('检查策略未确认，请重新打开此页核对。');
    if (version === generation) toast(value ? '已保存跳过自动检查的设置，原站需另行接入入口规则' : '已恢复自动检查');
  }, '跳过自动检查更新', () => !policyEnabled());
  policy.querySelector('input').disabled = !policyEnabled();
  const checks = compatData?.checks || [];
  const compatSection = el('section', { id: 'system-compatibility', class: 'rules-section' },
    card('兼容性检查', compatData?.checked_at ? `最近检查：${fmtTime(compatData.checked_at)}` : '尚未运行检查', compatErr ? el('div', { class: 'card-body' }, notice(`兼容性信息读取失败：${compatErr}`, 'error')) : [
      el('div', { class: 'card-body' }, policy,
        el('p', { class: 'caption' }, '仅影响自动查询，仍可手动检查。原站需在入口安装专用规则，本页不验证接入状态。'), [
        ['开发基准提交', compatData?.upstream_commit || '未记录'],
        ['上游最新提交', compatData?.latest_commit || '未获取'],
        ['版本状态', compatData?.update_skipped ? pill('本次已跳过') : compatData?.update_available ? pill('上游有更新，建议核查', 'amber') : compatData?.latest_commit ? pill('与开发基准一致', 'green') : pill('等待检查')]
      ].map(([k, v]) => el('div', { class: 'detail-row' }, el('span', { class: 'muted' }, k), el('span', { class: 'value code' }, v)))),
      checks.length ? table(['检查项', '状态', '说明'], checks.map(c => row([c.name, pill(c.ok ? '通过' : '未通过', c.ok ? 'green' : 'red'), el('div', { class: 'code' }, c.detail || '—')]))) : empty('尚未执行接口检查')
    ], button('↻  立即检查', () => run(() => api('/compatibility/check', 'POST', {}), '兼容性检查完成', 'compatibility'), 'primary')));
  return [compatSection, el('section', { id: 'system-audit', class: 'rules-section' }, auditCard(auditData, auditErr))];
}
function fallbackPage() {
  return [
    el('section', { id: 'system-fallback', class: 'rules-section' },
      card('关闭页内增强时的备用入口', '正常情况下请直接在 sub2api 原站「账号管理 / 用户管理」行内操作；未开启页内增强时可由此进入备用管理页。', el('div', { class: 'card-body fallback-links' },
        el('a', { href: '#accounts', class: 'button' }, helperIcon('database'), '账号管理（备用）'),
        el('a', { href: '#users', class: 'button' }, helperIcon('users'), '用户维护（备用）'))))
  ];
}
// One document per primary entry. The other hashes are bookmarks within that
// document; following one must not discard drafts, restart a poll or repeat GETs.
const routes = {
  rules: { rules: mailPage, 'mail-history': () => [mailHistoryCard(generation)], automations: automationsPage, smtp: smtpPage },
  schedules: { schedules: schedulesPage, groups: () => helperGroupOps.page(), 'subscription-exchange': subscriptionExchangePage },
  analytics: { analytics: analyticsPage, fingerprints: fingerprintAdminPage },
  rewards: { rewards: () => [rankingMetricsCard(generation)], settlements: settlementsPage },
  business: { business: businessPage },
  modules: { modules: modulesPage },
  appearance: { appearance: () => helperAppearance.page() },
  system: { system: systemPage, latency: latencyPage, compatibility: compatibilityPage, fallback: fallbackPage },
  accounts: { accounts: accountsPage }, users: { users: usersPage },
};
const bookmarks = {
  'reward-rules': ['rules', '#rules-automations'], 'group-sync': ['schedules', '[data-group-mode="sync"]'],
  'subscription-exchange': ['schedules', '#schedules-subscription-exchange'],
  pricing: ['business', '#business-pricing'], operations: ['business', '#business-operations'], costs: ['business', '#business-costs'],
  menu: ['modules', '#system-menu'], audit: ['system', '#system-audit'], overview: ['system', null],
};
function resolveRoute(hash) {
  const alias = Object.hasOwn(bookmarks, hash) ? bookmarks[hash] : null;
  const page = alias?.[0] || Object.keys(routes).find(key => Object.hasOwn(routes[key], hash)) || 'rules';
  const nav = ['accounts', 'users'].includes(page) ? 'system' : page;
  const title = page === 'accounts' ? '账号管理' : page === 'users' ? '用户维护' : views.find(([key]) => key === nav)[1];
  const section = Object.hasOwn(routes[page], hash) ? hash : page;
  return { page, nav, title, hash: alias ? hash : section,
    anchor: alias ? alias[1] : section === page ? null : `[data-block="${section}"]` };
}
let mountedPage = '', stopPositioning;
function positionPage() {
  stopPositioning?.();
  const target = resolveRoute(activePage.slice(1));
  const open = $('.settings-open');
  if (open) open.href = `/_helper/setup#${target.hash}`;
  if (mountedPage !== target.page) return;
  if (!target.anchor) { window.scrollTo({ top: 0, behavior: 'instant' }); return; }
  if (target.hash === 'latency') $('#system-latency')?.load();
  // A table above the destination can finish after it. Keep the bookmark in
  // view during initial layout, but never fight a user who starts scrolling.
  const align = () => $(target.anchor, main)?.scrollIntoView({ block: 'start', behavior: 'instant' });
  const controller = new AbortController();
  const observer = new ResizeObserver(align);
  const stop = () => { clearTimeout(timer); controller.abort(); observer.disconnect(); stopPositioning = null; };
  const timer = setTimeout(stop, 4000);
  stopPositioning = stop;
  for (const type of ['pointerdown', 'wheel', 'keydown', 'touchstart']) {
    window.addEventListener(type, stop, { once: true, passive: true, capture: true, signal: controller.signal });
  }
  observer.observe(main);
  align();
}
async function fillBlock(block, load) {
  const current = ++block.revision;
  const alive = () => block.isConnected && block.revision === current && authorized;
  try {
    const result = await load();
    if (!alive()) return;
    block.replaceChildren(...result.filter(Boolean));
    if (block.dataset.block === 'latency' && activePage === '#latency') $('#system-latency')?.load();
  } catch (error) {
    if (alive()) block.replaceChildren(notice(errorText(error), 'error'), button('重试', () => fillBlock(block, load), 'small'));
  }
}
function reloadSection(key) {
  if (key === true) return render(); // Standalone backup account/user screens.
  const block = $(`[data-block="${key}"]`, main);
  if (block) return fillBlock(block, routes[mountedPage][key]);
}
function cleanupPage() {
  stopPositioning?.(); mountedPage = '';
  pageAbort?.abort(); pageAbort = null;
  pageController?.destroy?.(); pageController = null;
  operationsView?.destroy(); operationsView = null;
  usersViewStop?.(); usersViewStop = null;
}
function centerTab(link) {
  const bar = link?.closest('.settings-tabs-scroll');
  if (!bar || !bar.clientWidth || bar.scrollWidth <= bar.clientWidth) return;
  const box = link.getBoundingClientRect(), view = bar.getBoundingClientRect();
  bar.scrollLeft += box.left - view.left - (view.width - box.width) / 2;
}
const tabStrip = $('.settings-tabs-scroll');
function updateTabEdge() {
  tabStrip.classList.toggle('more-tabs', tabStrip.scrollLeft + tabStrip.clientWidth < tabStrip.scrollWidth - 1);
}
tabStrip.addEventListener('scroll', updateTabEdge, { passive: true });
// Arrow keys move focus only. Loading a page can start a scan or prompt about a draft.
$('#navigation').addEventListener('keydown', event => {
  if (event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
  const links = Array.from(event.currentTarget.children), i = links.indexOf(event.target);
  if (i < 0) return;
  const index = { Home: 0, End: links.length - 1, ArrowLeft: (i + links.length - 1) % links.length, ArrowRight: (i + 1) % links.length }[event.key];
  if (!Number.isInteger(index)) return;
  event.preventDefault();
  links[index].focus();
  centerTab(links[index]);
});
window.addEventListener('resize', () => {
  centerTab($('#navigation :focus') || $('#navigation .active'));
  updateTabEdge();
});
async function render() {
  cleanupPage();
  const version = ++generation;
  activePage = location.hash;
  const target = resolveRoute(activePage.slice(1));
  const open = $('.settings-open');
  if (open) open.href = `/_helper/setup#${target.hash}`;
  if (target.page !== 'system' && showCredentialForm) {
    showCredentialForm = false;
    $('#connection-key').value = '';
    $('#connection-feedback').textContent = '';
  }
  setConnectionState(authorized);
  const navigationBar = $('#navigation');
  // Keep real links (including keyboard focus and open-in-new-tab) on route changes.
  if (!navigationBar.childElementCount) {
    navigationBar.append(...views.map(([key, text, icon]) => el('a', { href: `#${key}`, class: 'nav-item settings-tab' },
      el('span', { class: 'settings-tab-icon' }, helperIcon(icon, 'nav-icon')), el('span', { class: 'settings-tab-label' }, text))));
  }
  for (const link of navigationBar.children) {
    const selected = link.hash === `#${target.nav}`;
    link.classList.toggle('active', selected);
    if (selected) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
  centerTab(navigationBar.querySelector('.active'));
  updateTabEdge();
  if (!authorized && (sessionChecked || isNativeConsole)) { disconnected(); return; }
  // The active tab is the page title. render() names the main landmark for the requested page
  // here, once: a slower page finishing late must not rename the page that replaced it.
  main.setAttribute('aria-label', target.title);
  const loading = el('div', { class: 'loading' }, el('span', { class: 'spinner' }), '正在加载…');
  main.replaceChildren(loading);
  pageAbort = new AbortController();
  try {
    const status = await api('/status');
    if (version !== generation) return;
    state.status = status;
    authorized = true;
    sessionChecked = true;
    if (state.status.upstream_url && !$('#connection-url').value) $('#connection-url').value = state.status.upstream_url;
    setConnectionState(true);
    mountedPage = target.page;
    const sections = Object.entries(routes[target.page]);
    const blocks = sections.map(([key]) => {
      const block = el('div', { class: 'console-block', 'data-block': key }, loading.cloneNode(true));
      block.revision = 0;
      return block;
    });
    loading.replaceWith(...blocks);
    sections.forEach(([, load], index) => fillBlock(blocks[index], load));
    positionPage();
  } catch (error) {
    if (version !== generation) return;
    sessionChecked = true;
    if (!authorized) { disconnected(); return; }
    loading.replaceWith(notice(errorText(error), 'error'), button('重试', () => render(), 'primary'));
  }
}
async function handleDisconnect() {
  const controls = [$('#connect'), $('#toggle-connection-form'), $('#disconnect-summary')];
  controls.forEach(c => { c.disabled = true; });
  let revoked = false;
  try { await api('/connection/disconnect', 'POST', {}); revoked = true; }
  catch (_) { /* Always clear browser credentials even if the server is unreachable. */ }
  finally {
    token = ''; saveSession(''); authorized = false; sessionChecked = true; showCredentialForm = false;
    editor.close(); $('#connection-key').value = '';
    controls.forEach(c => { c.disabled = false; });
    $('#connection-feedback').textContent = revoked
      ? '当前浏览器会话已退出。服务端保存的 Key 与已启用的后台任务不受影响。'
      : '浏览器会话已清除，但服务端会话撤销未确认。已保存的后台任务仍会继续执行。';
    $('#connection-feedback').className = revoked ? 'connection-feedback' : 'connection-feedback warning';
    render();
  }
}
$('#disconnect-summary')?.addEventListener('click', handleDisconnect);
window.addEventListener('hashchange', () => {
  if (location.hash === activePage) return;
  if (authorized && mountedPage === resolveRoute(location.hash.slice(1)).page && !editor.open) {
    activePage = location.hash;
    positionPage();
    return;
  }
  const leave = () => {
    if ($('#connect').disabled || (showCredentialForm && $('#connection-key').value && !confirm('放弃尚未提交的管理员 Key？'))) return false;
    if (editor.open && editor.querySelector('form') && !confirm('放弃当前编辑并离开？')) return false;
    if (pageController?.canLeave?.() === false) return false;
    for (const node of main.querySelectorAll('.group-ops, #schedules-subscription-exchange, #system-accent, #system-menu, #system-mail form')) {
      if (node.canLeave?.() === false) return false;
    }
    return true;
  };
  if (authorized && !leave()) {
    history.replaceState(null, '', location.pathname + activePage);
    return;
  }
  if (editor.open) editor.close();
  render();
});
// A link to the current fragment does not emit hashchange (e.g. returning
// to the top of the selected primary page after scrolling down).
document.addEventListener('click', event => {
  if (event.defaultPrevented || event.button || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
  const link = event.target.closest?.('a[href^="#"]');
  if (link && !link.target && link.hash === activePage && mountedPage) {
    event.preventDefault(); positionPage();
  }
});
embedSetup();
initializeConnection();
