/* Native row enhancements for Wei-Shaw/sub2api v0.2.23.
 * SVG geometry and native control classes follow its Icon.vue and admin views.
 * Upstream portions are LGPL-3.0; see THIRD_PARTY_NOTICES.md and LICENSES/.
 * This bridge never reads refresh credentials or changes native login state.
 * A group's guide is folded into the official Use Key dialog; see useKeyModal().
 * An account run by one enabled plan is marked in its own row; see reconcilePlans().
 */
'use strict';
(() => {
  'use strict';
  if (window.__sub2apiHelperNative) return;
  window.__sub2apiHelperNative = true;
  const API = '/_helper/api';
  const bridge = document.currentScript;
  const bridgeVersion = bridge?.src && new URL(bridge.src).searchParams.get('v');
  let loadingPolls = false;
  function scanPolls() {
    if (typeof window.helperPolls?.native === 'function') {
      window.helperPolls.native({ request, token });
      return;
    }
    // The standard link works without JS. Do not load the editor and voting UI
    // on every page; load once, when the original application needs them.
    if (loadingPolls || !document.querySelector('#announcement-form, .markdown-body a[href^="/custom/sub2api-helper-polls?poll="]')) return;
    loadingPolls = true;
    const suffix = /^[0-9a-f]{12}$/.test(bridgeVersion) ? `?v=${bridgeVersion}` : '';
    const style = document.createElement('link'), script = document.createElement('script');
    style.rel = 'stylesheet'; style.href = `/_helper/static/polls.css${suffix}`;
    script.src = `/_helper/static/polls.js${suffix}`;
    if (bridge?.nonce) style.nonce = script.nonce = bridge.nonce;
    script.onload = scheduleScan;
    document.head.append(style, script);
  }

  // Match AppLayout.vue, not another sticky header. The mobile backdrop may
  // sit between the sidebar and the main column. Only this shell gets an inset.
  const CAMPAIGN_MAIN = '#app > .min-h-screen > aside.sidebar ~ div.relative.min-h-screen > header.glass.sticky.top-0 + main';
  const CAMPAIGN_THEMES = ['violet', 'blue', 'teal', 'amber', 'rose'];
  let campaigns = null, pageHidden = false;
  // Local preferences only. Never use decoded, unverified claims for authorization.
  function campaignUserScope(jwt) {
    let prefix = 't_', key = jwt;
    try {
      const parts = jwt.split('.');
      if (parts.length === 3) {
        const bytes = atob(parts[1].replace(/-/g, '+').replace(/_/g, '/'));
        const payload = JSON.parse(new TextDecoder().decode(Uint8Array.from(bytes, c => c.charCodeAt(0))));
        const user = [payload.sub, payload.user_id, payload.id, payload.email]
          .find(value => typeof value === 'number' || (typeof value === 'string' && value.trim()));
        if (user !== undefined) { prefix = 'u_'; key = String(user); }
      }
    } catch (_) { /* Opaque or malformed credentials use only their fingerprint. */ }
    let hash = 0x811c9dc5;
    for (const byte of new TextEncoder().encode(key)) hash = Math.imul(hash ^ byte, 0x01000193);
    return prefix + (hash >>> 0).toString(16).padStart(8, '0');
  }
  function campaignSig(item) {
    return JSON.stringify([item.id || '', item.text || '', item.end_at || '', item.banner_theme || 'violet', item.banner_template || '']);
  }
  const dismissedFallback = new Map();
  function writeDismissed(scope, map) {
    const key = `helper:campaign-dismissed:${scope}`;
    try {
      if (map.size) localStorage.setItem(key, JSON.stringify(Object.fromEntries(map)));
      else localStorage.removeItem(key);
      dismissedFallback.delete(scope);
    } catch (_) { dismissedFallback.set(scope, map); }
  }
  function readDismissed(scope) {
    let map = dismissedFallback.get(scope);
    if (!map) {
      try { map = new Map(Object.entries(JSON.parse(localStorage.getItem(`helper:campaign-dismissed:${scope}`) || '{}'))); }
      catch (_) { map = new Map(); }
    }
    const count = map.size, now = Date.now();
    for (const [sig, end] of map) if (!Number.isFinite(end) || end <= now) map.delete(sig);
    if (map.size !== count) writeDismissed(scope, map);
    return map;
  }
  function sizeCampaign(view) {
    if (campaigns !== view || !view.bar.isConnected) return;
    const height = `${view.bar.offsetHeight}px`;
    if (view.layout.style.getPropertyValue('--helper-campaign-height') !== height) {
      view.layout.style.setProperty('--helper-campaign-height', height);
    }
  }
  function removeCampaignBar(view) {
    view.size?.disconnect();
    view.bar.remove();
    view.layout.removeAttribute('data-helper-campaign');
    view.layout.style.removeProperty('--helper-campaign-height');
  }
  function stopCampaigns() {
    if (!campaigns) return;
    campaigns.controller.abort();
    clearTimeout(campaigns.poll); clearTimeout(campaigns.tick);
    removeCampaignBar(campaigns); campaigns = null;
  }
  function scanCampaigns() {
    const main = window === window.top && !pageHidden && !document.hidden && state.observedToken && document.querySelector(CAMPAIGN_MAIN);
    if (!main) return stopCampaigns();
    const layout = main.parentElement.parentElement;
    if (campaigns) {
      // Vue may replace the whole layout without changing our session or poll cadence.
      campaigns.main = main;
      if (layout !== campaigns.layout) {
        removeCampaignBar(campaigns);
        campaigns.layout = layout;
      }
      if (campaigns.items.length && campaigns.bar.parentNode !== document.body) drawCampaign(campaigns);
      return;
    }
    const text = element('span', { dir: 'auto' }), days = document.createTextNode('');
    const digits = Array.from({ length: 3 }, () => document.createTextNode(''));
    const [hh, mm, ss] = digits.map(node => element('b', {}, node));
    const label = document.createTextNode('限时');
    const time = element('time', { role: 'timer' }, element('span', {}, label), days, hh, ':', mm, ':', ss);
    const close = element('button', { type: 'button', class: 'helper-campaign-close', 'aria-label': '关闭活动提示', title: '关闭' }, icon('x'));
    const bar = element('div', { class: 'helper-campaign-banner' }, time, text, close);
    const scope = campaignUserScope(state.observedToken);
    const view = { main, layout, bar, text, label, time, days, digits, scope, controller: new AbortController(), items: [], start: performance.now() };
    close.addEventListener('click', () => {
      if (!currentCampaigns(view)) return;
      const dismissed = readDismissed(scope), now = performance.now();
      // Persist the server's remaining lifetime on the local wall clock, including on skewed clients.
      for (const item of view.items) if (item.end > now) dismissed.set(item.sig, Date.now() + (item.end - now));
      writeDismissed(scope, dismissed);
      view.items = []; clearTimeout(view.tick); removeCampaignBar(view);
    });
    campaigns = view;
    refreshCampaigns(view);
  }
  function currentCampaigns(view) {
    if (campaigns !== view) return false;
    if (!document.hidden && token() === state.observedToken && view.main.isConnected && view.main.matches(CAMPAIGN_MAIN)) return true;
    stopCampaigns(); scheduleScan(); return false;
  }
  async function refreshCampaigns(view) {
    if (!currentCampaigns(view)) return;
    let data;
    try { data = await request('/native/campaigns', 'GET', undefined, view.controller.signal); }
    catch (_) { /* Never leave a previous announcement up on an unverified session. */ }
    if (!currentCampaigns(view)) return;
    // Convert server deadlines to the monotonic browser clock, not the user's wall clock.
    const server = typeof data?.now === 'string' ? Date.parse(data.now) : NaN;
    const received = performance.now(), dismissed = readDismissed(view.scope);
    view.items = Number.isFinite(server) && Array.isArray(data.items) ? data.items
      .filter(item => typeof item?.text === 'string' && item.text.trim() && typeof item.end_at === 'string')
      .map(item => ({ sig: campaignSig(item), text: item.text, end: received + (Date.parse(item.end_at) - server),
        preset: item.banner_template === 'drop' || item.banner_template === 'compare',
        theme: CAMPAIGN_THEMES.includes(item.banner_theme) ? item.banner_theme : 'violet' }))
      .filter(item => !dismissed.has(item.sig)) : [];
    drawCampaign(view);
    view.poll = setTimeout(() => refreshCampaigns(view), 30000);
  }
  function drawCampaign(view) {
    if (!currentCampaigns(view)) return;
    clearTimeout(view.tick);
    const now = performance.now();
    view.items = view.items.filter(item => item.end > now);
    if (!view.items.length) { removeCampaignBar(view); return; }
    const item = view.items[Math.floor((now - view.start) / 6000) % view.items.length];
    const remaining = item.end - now, seconds = Math.ceil(remaining / 1000);
    const days = Math.floor(seconds / 86400);
    const hms = [Math.floor(seconds / 3600) % 24, Math.floor(seconds / 60) % 60, seconds % 60];
    // Only rebuild the styled, text-only copy when rotating messages. Timer
    // ticks must not wake the page-wide row observer with child-list mutations.
    if (view.copy !== item.text || view.preset !== item.preset) {
      const parts = item.preset ? item.text.split(/( \d{1,6}(?:\.\d{1,4})?×)/).flatMap((part, i, all) => {
        if (i % 2 === 0) return part;
        const before = all[i + 1] === ' →';
        if (!before && all[i - 1] !== ' →' && i !== all.length - 2) return part;
        return [' ', element(before ? 's' : 'strong', {}, part.slice(1))];
      }) : [item.text];
      view.text.replaceChildren(...parts);
      view.label.data = item.preset ? '限时特惠' : '限时';
      view.copy = item.text;
      view.preset = item.preset;
    }
    if (view.bar.dataset.bannerTheme !== item.theme) view.bar.dataset.bannerTheme = item.theme;
    view.time.dateTime = `PT${seconds}S`;
    view.days.data = days ? `${days} 天` : '';
    hms.forEach((value, index) => { view.digits[index].data = String(value).padStart(2, '0'); });
    if (view.bar.parentNode !== document.body) {
      document.body.append(view.bar);
      view.layout.setAttribute('data-helper-campaign', '');
      if (window.ResizeObserver) {
        view.size ??= new ResizeObserver(() => sizeCampaign(view));
        view.size.observe(view.bar);
      }
      sizeCampaign(view);
    } else if (!view.size) sizeCampaign(view);
    view.tick = setTimeout(() => drawCampaign(view), Math.ceil(remaining - (seconds - 1) * 1000));
  }

  // Only an explicit Server-Timing signal from the optional ingress rule means
  // a check was skipped. A slow, failed or ordinary request is not evidence.
  let updateSkipped = false, lastCheckStart = -1;
  function observeUpdateChecks() {
    if (!window.PerformanceObserver?.supportedEntryTypes?.includes('resource')) return;
    const observer = new PerformanceObserver(list => {
      for (const entry of list.getEntries()) {
        if (entry.startTime < lastCheckStart || !['xmlhttprequest', 'fetch'].includes(entry.initiatorType)) continue;
        if (!entry.name.startsWith(location.origin + '/api/v1/admin/system/check-updates')) continue;
        const url = new URL(entry.name);
        if (url.pathname !== '/api/v1/admin/system/check-updates') continue;
        lastCheckStart = entry.startTime;
        const skipped = entry.serverTiming?.some(metric => metric.name === 'helper-skip-update');
        if (!skipped && !(entry.responseStatus >= 200 && entry.responseStatus < 300)) continue;
        updateSkipped = Boolean(skipped);
        scheduleScan();
      }
    });
    observer.observe({ type: 'resource', buffered: true });
  }
  function updateCheckHint() {
    const header = document.querySelector('aside.sidebar .sidebar-header .sidebar-brand');
    const badge = header?.querySelector(':scope > div.relative > button');
    if (!badge) return;
    const root = badge.parentElement;
    const label = '未自动检查更新，请点刷新手动查询';
    const status = root.querySelector(':scope > div > div.p-4 > div.text-center > p.text-xs');
    if (updateSkipped) {
      if (badge.title !== label) { badge.dataset.helperPriorTitle = badge.title; badge.title = label; }
      if (status && status.textContent !== label) {
        status.dataset.helperPriorStatus = status.textContent;
        status.textContent = label;
      }
    } else {
      if (badge.title === label) badge.title = badge.dataset.helperPriorTitle || '';
      if (status?.textContent === label) status.textContent = status.dataset.helperPriorStatus || '';
      delete badge.dataset.helperPriorTitle;
      if (status) delete status.dataset.helperPriorStatus;
    }
  }
  const TABLE = '.table-page-layout .table-scroll-container';
  const BUTTON = 'helper-native-action shrink-0 whitespace-nowrap flex flex-col items-center gap-0.5 rounded-lg p-1.5 text-gray-500 transition-colors hover:bg-gray-100 hover:text-primary-600 dark:hover:bg-dark-700 dark:hover:text-primary-400';
  const DAYS = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];
  const DEFAULT_TEMPLATES = [
    { id: 'builtin:inactive', name: '长期未使用提醒', subject: '账户长期未使用提醒', body: '您好 {username}，您的账户近期未使用，请及时登录查看。如有疑问请联系管理员。', builtin: true },
    { id: 'builtin:maintenance', name: '服务维护通知', subject: '服务维护通知', body: '您好 {username}，服务将进行维护，请留意管理员后续通知。', builtin: true },
  ];
  // UseKeyModal.vue as v0.2.23 to v0.2.27 render it through BaseDialog.vue: one panel, whose body holds
  // one root with the description, the client tabs and the code. Only this structure is matched.
  const OVERLAYS = 'body > .modal-overlay';
  const USE_KEY_MODAL = 'body > div.modal-overlay[role="dialog"][aria-modal="true"]';
  const OFF = 'data-helper-guide-off';
  const TAB_CLASS = 'whitespace-nowrap py-2.5 px-1 border-b-2 font-medium text-sm transition-colors';
  const TAB_ON = 'border-primary-500 text-primary-600 dark:text-primary-400';
  const TAB_OFF = 'border-transparent text-gray-500 hover:text-gray-700 hover:border-gray-300 dark:text-gray-400 dark:hover:text-gray-300';
  // The width below which DataTable.vue shows cards instead of the table.
  const NARROW = window.matchMedia('(max-width: 767px)');
  const OPEN_WINDOW = 2000;
  const state = { key: '', phase: 'idle', status: {}, error: '', scheduled: false, dialog: null, generation: 0, observedToken: undefined, useKey: null };
  const paths = {
    clock: 'M12 6v6h4.5m4.5 0a9 9 0 11-18 0 9 9 0 0118 0z',
    alarm: 'M12 9v4l2.5 1.5M7 19l-2 2m12-2 2 2M3 7l4-4m14 4-4-4M20 13a8 8 0 1 1-16 0 8 8 0 0 1 16 0z',
    heartbeat: 'M4 10.5C.5 4 8 1 12 6c4-5 11.5-2 8 4.5M5.5 15l6.5 6 6.5-6M2 12.5h6l2.5-4.5 3 9 2.2-4.5H22',
    fingerprint: 'M3 9a9.5 9.5 0 0 1 18 0M3 13c0 1-.2 2-.6 3M21 13a28 28 0 0 1-.9 6M5 19c1-2 1-4.5 1-7a6 6 0 0 1 12 0c0 3-.4 6-1.4 9M8 21c.9-2.2 1.2-4.2 1.2-6.5V12a2.8 2.8 0 0 1 5.6 0v2m-.3 3a20 20 0 0 1-1.3 5M12 12c0 3 0 6-1 8',
    mail: 'M21.75 6.75v10.5a2.25 2.25 0 01-2.25 2.25h-15a2.25 2.25 0 01-2.25-2.25V6.75m19.5 0A2.25 2.25 0 0019.5 4.5h-15a2.25 2.25 0 00-2.25 2.25m19.5 0v.243a2.25 2.25 0 01-1.07 1.916l-7.5 4.615a2.25 2.25 0 01-2.36 0L3.32 8.91a2.25 2.25 0 01-1.07-1.916V6.75',
    book: 'M12 5.5c-3-2-6-2-9-1v14c3-1 6-1 9 1 3-2 6-2 9-1v-14c-3-1-6-1-9 1Zm0 0v14',
    card: 'M2.25 8.25h19.5M2.25 10.5h19.5M6.75 15h3.75M5.25 4.5h13.5a3 3 0 0 1 3 3v9a3 3 0 0 1-3 3H5.25a3 3 0 0 1-3-3v-9a3 3 0 0 1 3-3Z',
    trophy: 'M6 3h12v6a6 6 0 1 1-12 0V3Zm0 2H2v2a5 5 0 0 0 5 5m11-7h4v2a5 5 0 0 1-5 5m-5 3v4m-4 2h8m-6-2h4',
    alert: 'M12 9v4m0 3h.01M10.3 4.2 2.6 18a2 2 0 0 0 1.7 3h15.4a2 2 0 0 0 1.7-3L13.7 4.2a2 2 0 0 0-3.4 0Z',
    check: 'M9 12l2 2 4-5m6 3a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z',
    x: 'M6 18L18 6M6 6l12 12',
  };
  function element(tag, properties = {}, ...children) {
    const result = document.createElement(tag);
    for (const [key, value] of Object.entries(properties)) {
      if (value === undefined || value === null) continue;
      if (key === 'class') result.className = value;
      else if (key.startsWith('on')) result.addEventListener(key.slice(2), value);
      else if (['value', 'disabled', 'checked', 'hidden', 'readOnly', 'required'].includes(key)) result[key] = value;
      else result.setAttribute(key, String(value));
    }
    for (const child of children.flat(Infinity)) {
      if (child !== null && child !== undefined && child !== false) result.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return result;
  }
  function icon(name) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    for (const [key, value] of Object.entries({ viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', 'stroke-width': '1.5', class: 'h-4 w-4', 'aria-hidden': 'true' })) svg.setAttribute(key, value);
    const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    path.setAttribute('d', paths[name]); path.setAttribute('stroke-linecap', 'round'); path.setAttribute('stroke-linejoin', 'round'); svg.append(path); return svg;
  }
  function button(text, action, classes = 'btn btn-secondary') { return element('button', { type: 'button', class: classes, onclick: action }, text); }
  let fieldSequence = 0;
  function field(label, control, hint) {
    const simple = control.matches('input,select,textarea');
    if (simple && !control.id) control.id = `helper-native-field-${++fieldSequence}`;
    return element('div', { class: 'helper-native-field' }, element(simple ? 'label' : 'span', { class: 'input-label', ...(simple ? { for: control.id } : {}) }, label), control, hint ? element('small', { class: 'input-hint' }, hint) : null);
  }
  function input(name, value, type = 'text', properties = {}) { return element('input', { class: ['radio', 'checkbox'].includes(type) ? 'helper-native-check' : 'input', name, type, value, ...properties }); }
  function loadingMessage(text) { return element('p', { class: 'helper-native-message helper-native-loading', role: 'status' }, element('span', { class: 'helper-native-spinner', 'aria-hidden': 'true' }), text); }
  function message(text, kind = '') { return element('p', { class: `helper-native-message ${kind}`, role: kind === 'error' ? 'alert' : 'note' }, text); }
  function currentKind() {
    if (/^\/redeem\/?$/.test(location.pathname) && window === window.top && token()) return 'redeem';
    return /^\/keys\/?$/.test(location.pathname) ? 'keys' : location.pathname.match(/^\/admin\/(accounts|users|groups)\/?$/)?.[1] || null;
  }
  function token() { try { return localStorage.getItem('auth_token') || ''; } catch (_) { return ''; } }
  function validID(value) { return typeof value === 'string' && /^[1-9][0-9]*$/.test(value) && Number.isSafeInteger(Number(value)) ? value : null; }
  function visible(node) { return node.isConnected && node.getClientRects().length > 0 && !node.closest('[hidden], [aria-hidden="true"]'); }
  function errorMessage(error) { return error?.message || '助手请求未完成，请稍后重试。'; }
  const EXCHANGE = '/native/subscription-exchange/';
  function exchangeLocale() {
    let locale = document.documentElement.lang;
    try { locale ||= localStorage.getItem('locale'); } catch (_) { /* Optional preference. */ }
    return /^[a-z]{2,8}(-[a-z0-9]{1,8})*$/i.test(locale || '') ? locale : '';
  }
  async function request(path, method = 'GET', body, signal, out) {
    const credential = token(), kind = currentKind();
    const locale = path.startsWith(EXCHANGE) && exchangeLocale();
    if (!credential) throw new Error('请先登录 sub2api。');
    // First-time provisioning verifies the group, account and Key in several upstream round trips.
    const timeout = path.endsWith('/fingerprint/confirm') || path.includes('/fingerprint/resources/') ? 60000 : 15000;
    const controller = new AbortController(), timer = setTimeout(() => controller.abort(), timeout);
    // A caller may abandon a read it no longer waits for; an answer that still comes back changes nothing.
    const abandon = () => controller.abort();
    signal?.addEventListener('abort', abandon);
    if (signal?.aborted) controller.abort();
    // A Blob or a byte array is the upload itself: no JSON, no content type of ours.
    const raw = body instanceof Blob || body instanceof ArrayBuffer || ArrayBuffer.isView(body);
    try {
      const response = await fetch(API + path, { method, credentials: 'omit', redirect: 'error', signal: controller.signal,
        headers: { Authorization: `Bearer ${credential}`, 'X-Admin-UI-Request': '1', ...(locale ? { 'X-Locale': locale } : {}),
          ...(body !== undefined && !raw ? { 'Content-Type': 'application/json' } : {}) },
        ...(body !== undefined ? { body: raw ? body : JSON.stringify(body) } : {}) });
      if (out && typeof out === 'object') out.headers = response.headers;
      let data; try { data = await response.json(); } catch (_) { throw new Error('助手响应格式不兼容，请检查代理和版本。'); }
      if (!response.ok) {
        let detail = typeof data?.detail === 'string' ? data.detail : data?.detail?.message || '助手拒绝了此操作。';
        // Only the pre-call contract can promise that no model request was made.
        if (path.includes('/fingerprint') && data?.detail?.code === 'probe_rate_limited') {
          detail = '助手拒绝了此操作。';
          const operation = method === 'POST' && /^\/accounts\/[1-9]\d*\/fingerprint\/(preview|confirm)$/.exec(path)?.[1];
          const { stage } = data.detail, retry = response.headers.get('Retry-After');
          if (response.status === 429 && operation && (stage === 'settings' || stage === 'identity' || stage === operation) &&
              /^[1-9]\d*$/.test(retry) && Number.isSafeInteger(Number(retry) * 1000)) {
            const labels = { settings: '核对站点设置', identity: '核对管理员身份', preview: '验证预检', confirm: '确认前检查' };
            const reason = `原站面板限流（${labels[stage]}），本次未发起模型请求。`;
            throw Object.assign(new Error(reason), { status: 429, code: 'probe_rate_limited', retryAfter: Number(retry) });
          }
        }
        if (response.status === 429) { const retry = response.headers.get('Retry-After'); detail = /^\d+$/.test(retry || '') ? `操作过于频繁，请 ${retry} 秒后重试。` : '操作过于频繁，请稍后再试。'; }
        // A notice can appear above any list. Its access errors belong to the
        // poll, not to the scheduling or mail buttons underneath the popup.
        if (!path.startsWith('/native/') && !path.includes('/fingerprint') && (kind === 'accounts' || kind === 'users') && !signal?.aborted && currentKind() === kind && token() === credential && (response.status === 401 || response.status === 403)) { state.phase = 'error'; state.error = detail; scheduleScan(); }
        const error = Object.assign(new Error(detail), { status: response.status });
        if (response.status === 409 && path.includes('/fingerprint/') && ['dispatch_paused', 'resource_issue'].includes(data?.detail?.code)) {
          error.code = data.detail.code; error.until = data.detail.until;
        }
        throw error;
      }
      return data;
    } catch (error) {
      if (error.name === 'AbortError') throw new Error('助手请求超时，请检查服务后重试。');
      if (error instanceof TypeError) throw new Error('无法连接助手服务，请检查代理与网络。');
      throw error;
    } finally { clearTimeout(timer); signal?.removeEventListener('abort', abandon); }
  }
  function revokeNativeSession(credential) {
    // Logout remains entirely upstream-owned. This separate request only
    // invalidates Helper sessions associated with the previously observed JWT.
    try {
      void fetch(API + '/session/revoke', { method: 'POST', credentials: 'omit', redirect: 'error', keepalive: true,
        headers: { Authorization: `Bearer ${credential}`, 'X-Admin-UI-Request': '1' } }).catch(() => {});
    } catch (_) { /* Best effort: local cleanup must never depend on the network. */ }
  }
  function checkIdentity() {
    const credential = token();
    if (state.observedToken !== credential) {
      stopCampaigns(); clearRedeem(); clearClaims(); clearResources();
      if (state.observedToken) {
        if (fingerprintLink) { fingerprintLink.handled = true; fingerprintLink.controller?.abort(); }
        revokeNativeSession(state.observedToken);
      }
      if (state.useKey && state.useKey.credential !== credential) clearUseKey();
      closeDialog(); state.observedToken = credential; state.key = ''; state.phase = 'idle';
    }
    if (!currentKind() && state.dialog) closeDialog();
    return credential;
  }
  function closeDialog() {
    state.generation++;
    const dialog = state.dialog; state.dialog = null;
    if (dialog) { if (dialog.open) dialog.close(); dialog.remove(); }
  }
  function openDialog(title) {
    closeDialog();
    const generation = state.generation;
    const dialog = element('dialog', { class: 'modal-content helper-native-dialog', 'aria-label': title });
    const body = element('div', { class: 'modal-body helper-native-body' }, loadingMessage('正在读取最新数据…'));
    const footer = element('div', { class: 'modal-footer helper-native-footer' });
    const heading = element('h3', { class: 'modal-title' }, title);
    const close = button(icon('x'), closeDialog, 'btn btn-ghost btn-icon'); close.setAttribute('aria-label', '关闭');
    dialog.append(element('div', { class: 'modal-header' }, heading, close), body, footer);
    dialog.addEventListener('cancel', () => closeDialog());
    document.body.append(dialog); state.dialog = dialog; dialog.showModal();
    tipHide();
    return { dialog, body, footer, heading, current: () => state.dialog === dialog && generation === state.generation };
  }
  // RedeemView.vue owns its form and every child. Only add a sibling, and only
  // while the same authenticated form is mounted. A disabled feature stays quiet.
  let redeemMount = null;
  function clearRedeem() {
    if (!redeemMount) return;
    redeemMount.controller.abort(); redeemMount.wrapper.remove(); redeemMount = null;
    if (state.dialog?.classList.contains('helper-subex-dialog')) closeDialog();
  }
  function redeemForm() {
    const form = document.querySelector('#app .card > .p-6 > form input#code')?.closest('form');
    return form?.querySelector('button[type="submit"].btn.btn-primary') ? form : null;
  }
  function liveRedeem(mount) {
    return redeemMount === mount && currentKind() === 'redeem' && state.observedToken === token() && redeemForm() === mount.form;
  }
  function hasOffers(data) { return data?.enabled === true && Array.isArray(data.offers) && data.offers.length > 0; }
  function scanRedeem() {
    const form = redeemForm();
    if (form === redeemMount?.form) {
      if (redeemMount.enabled && form.nextElementSibling !== redeemMount.wrapper) form.after(redeemMount.wrapper);
      return;
    }
    clearRedeem();
    if (!form) return;
    const glyph = icon('card'); glyph.setAttribute('class', 'h-5 w-5 mr-2');
    const open = button([glyph, '使用余额兑换订阅'], () => openExchange(mount), 'btn btn-primary w-full py-3 helper-redeem-sub-btn');
    const wrapper = element('div', { class: 'mt-3 helper-redeem-sub-wrap' }, open);
    const mount = { form, open, wrapper, enabled: false, controller: new AbortController() };
    redeemMount = mount;
    request(EXCHANGE + 'offers', 'GET', undefined, mount.controller.signal).then(data => {
      if (!liveRedeem(mount) || !hasOffers(data)) return;
      mount.enabled = true; form.after(wrapper);
    }).catch(() => { /* Older helpers and unsupported sessions leave the original form alone. */ });
  }
  function exchangeCard(offer, balance, choose) {
    const status = offer.subscription_status;
    const insufficient = !(Number(balance) >= Number(offer.price));
    const badge = status === 'suspended' ? '已暂停 · 不可自助兑换' : status === 'active'
      ? `生效中，到期 ${offer.current_expires_at?.slice(0, 10) || '待确认'} · 兑换将重置` : status === 'expired' ? '已过期，兑换将重开' : '未订阅';
    const limits = [['daily_limit_usd', '日'], ['weekly_limit_usd', '周'], ['monthly_limit_usd', '月']]
      .filter(([key]) => offer[key] != null).map(([key, label]) => `${label}上限 $${offer[key]}`);
    return element('button', { type: 'button', class: 'helper-subex-card', disabled: status === 'suspended' || insufficient,
      onclick: () => choose(offer.id) },
    element('span', { class: 'helper-subex-line' }, element('strong', {}, offer.title || offer.group_name),
      element('strong', {}, `$${offer.price} · ${offer.validity_days} 天`)),
    element('span', { class: 'helper-subex-line' }, offer.title && offer.title !== offer.group_name ? offer.group_name : null,
      offer.platform && element('span', { class: 'helper-subex-pill' }, offer.platform),
      element('span', { class: 'helper-subex-pill' }, badge), insufficient && element('strong', {}, '余额不足')),
    limits.length ? element('span', {}, limits.join(' · ')) : null,
    offer.description ? element('span', { class: 'helper-native-message' }, offer.description) : null);
  }
  function openExchange(mount) {
    if (!liveRedeem(mount) || !mount.enabled || mount.open.disabled) return;
    const view = openDialog('使用余额兑换订阅');
    view.dialog.classList.add('helper-subex-dialog');
    const current = () => view.current() && liveRedeem(mount);
    const primary = (label, action) => button(label, action, 'btn btn-primary');
    function show(step, content, ...actions) {
      view.body.replaceChildren(element('div', { class: 'helper-native-form' }, element('strong', {}, step), content));
      view.body.scrollTop = 0; view.footer.replaceChildren(...actions);
    }
    async function select() {
      if (!current()) return;
      view.footer.replaceChildren(); view.body.replaceChildren(loadingMessage('正在读取可用余额和订阅…'));
      let data;
      try { data = await request(EXCHANGE + 'offers', 'GET', undefined, mount.controller.signal); }
      catch (_) { /* The feature may have been withdrawn since the initial read. */ }
      if (!current()) return;
      if (!hasOffers(data)) { mount.enabled = false; mount.wrapper.remove(); closeDialog(); return; }
      show('1 / 3 · 选择订阅', [element('p', { class: 'helper-native-summary' }, `当前可用余额：$${data.balance}`),
        data.offers.map(offer => exchangeCard(offer, data.balance, quote))], button('取消', closeDialog));
    }
    function failure(error, id, submitted) {
      const unknown = (submitted && (!error.status || error.status >= 500)) ||
        (error.status === 409 && /正在处理|待人工核对|请勿重复提交/.test(error.message));
      const retry = !unknown && (error.status === 409 || error.status === 410);
      const text = unknown && !error.status ? '无法确认兑换结果，请先核对余额及订阅，切勿重复提交。' : errorMessage(error);
      const actions = [unknown ? button('关闭', closeDialog) : button('返回选择', select)];
      if (retry) actions.push(primary('重新获取报价', () => quote(id)));
      show('2 / 3 · 确认报价', message(text, 'error'), ...actions);
    }
    async function quote(id) {
      if (!current()) return;
      view.footer.replaceChildren(); view.body.replaceChildren(loadingMessage('正在核实订阅和报价…'));
      let data;
      try { data = await request(EXCHANGE + 'quote', 'POST', { offer_id: id }, mount.controller.signal); }
      catch (error) { if (current()) failure(error, id, false); return; }
      if (!current()) return;
      const reset = data.will_reset === true;
      const confirm = primary('确认使用余额兑换', () => submit(id, data.quote_token, reset, confirm, consent));
      const consent = element('input', { type: 'checkbox', required: true, onchange: () => { confirm.disabled = !consent.checked; } });
      confirm.disabled = reset;
      show('2 / 3 · 确认报价', [
        element('div', { class: 'helper-native-summary' }, element('strong', {}, `${data.group_name} · ${data.validity_days} 天`),
          element('p', {}, `余额扣款：-$${data.price}`), element('p', {}, `可用余额：$${data.balance_before} → $${data.balance_after}`)),
        reset && element('div', { class: 'helper-native-shared helper-subex-warn' },
          element('strong', { class: 'helper-native-shared-title' }, `当前订阅仍在生效，到期日：${data.current_expires_at?.slice(0, 10) || '待确认'}。`),
          element('p', {}, `兑换会立即撤销当前订阅，剩余天数作废、不叠加。日、周、月已用额度全部清零，从今天起重新计算 ${data.validity_days} 天。`),
          element('label', {}, consent, '我已知晓并同意重置当前订阅，原剩余天数不叠加')),
      ], button('返回选择', select), confirm);
    }
    async function submit(id, quoteToken, reset, confirm, consent) {
      if (!current() || confirm.disabled || (reset && !consent.checked)) return;
      confirm.disabled = mount.open.disabled = true;
      view.footer.replaceChildren(); view.body.replaceChildren(loadingMessage('兑换处理中，请勿重复提交…'));
      try {
        const result = await request(EXCHANGE + 'redeem', 'POST', { quote_token: quoteToken, confirm_reset: reset });
        if (!current()) return;
        if (result?.ok !== true) throw new Error();
        show('3 / 3 · 兑换成功', element('div', { class: 'helper-subex-success', role: 'status' },
          element('strong', {}, `${result.group_name} · ${result.validity_days} 天`),
          element('p', {}, `新到期日：${result.new_expires_at?.slice(0, 10) || '请刷新后查看'}`),
          element('p', {}, `剩余余额：${result.new_balance == null ? '请刷新后查看' : '$' + result.new_balance}`),
          result.reset && element('p', {}, '原订阅已重置，使用额度已清零。')),
        primary('完成并刷新页面', () => location.reload()));
      } catch (error) { if (current()) failure(error, id, true); }
      finally { mount.open.disabled = false; }
    }
    select();
  }
  // The ranking frame handles its own claims. Elsewhere, check once per signed-in
  // AppLayout session; queued results never displace another open dialog.
  let rewards = null;
  function clearClaims() {
    if (!rewards) return;
    rewards.controller.abort(); clearInterval(rewards.timer);
    rewards.dialog?.close(); rewards.dialog?.remove(); rewards = null;
  }
  function resumeClaims() {
    if (rewards && !rewards.submitting && Date.now() - rewards.checked >= 300000) clearClaims();
  }
  function scanClaims() {
    if (window !== window.top || pageHidden || document.hidden || !state.observedToken || !document.querySelector(CAMPAIGN_MAIN)) return;
    if (/^\/custom\/sub2api-helper-ranking\/?$/.test(location.pathname)) {
      // A claim can be consumed in the frame. Don't pop an earlier snapshot on exit.
      if (!rewards?.submitting && (rewards?.loading || rewards?.claims || rewards?.dialog)) clearClaims();
      return;
    }
    if (!rewards) {
      const view = { scope: campaignUserScope(state.observedToken), checked: Date.now(), controller: new AbortController(), loading: true };
      rewards = view;
      request('/native/rewards/pending', 'GET', undefined, view.controller.signal).then(data => {
        if (view !== rewards || token() !== state.observedToken || !Array.isArray(data?.claims) || !data.claims.length) return;
        view.claims = data.claims;
        scheduleScan();
      }).catch(() => { /* Optional on older installations. */ }).finally(() => { view.loading = false; });
    }
    if (!rewards.claims || rewards.dialog || document.querySelector('dialog[open], body > .modal-overlay')) return;
    const claims = rewards.claims;
    rewards.claims = null;
    const key = month => `helper:reward-later:${rewards.scope}:${month}`;
    const first = claims.find(item => {
      if (!/^\d{4}-\d{2}$/.test(item?.month) || !(Date.parse(item.claim_expires_at) > Date.now())) return false;
      try { return !sessionStorage.getItem(key(item.month)); } catch (_) { return true; }
    });
    if (!first) return;
    const awards = claims.filter(item => item === first || (first.choice_group && item?.month === first.month && item.choice_group === first.choice_group));
    showClaim(rewards, awards, key(first.month));
  }
  function showClaim(view, awards, laterKey) {
    const first = awards[0], dual = awards.length > 1, deadline = Date.parse(first.claim_expires_at);
    const dialog = element('dialog', { class: 'helper-native-claim-dialog', 'aria-labelledby': 'helper-claim-title' });
    const title = text => element('h2', { id: 'helper-claim-title', tabindex: '-1', autofocus: true }, text);
    const clock = document.createTextNode('');
    const current = () => rewards === view && token() === state.observedToken && dialog.open;
    let selected = awards.reduce((a, b) => Number(a.amount) >= Number(b.amount) ? a : b);
    const claim = button('', submit, 'helper-claim-primary');
    const later = button('稍后再领', defer, 'helper-claim-later');
    const radios = [];
    function choose(award) {
      selected = award;
      claim.textContent = dual ? `确认领取所选奖励（$${award.amount}）` : `立即领取 $${award.amount}`;
    }
    const cards = awards.map(award => {
      const economical = award.award_type === 'economical';
      const name = economical ? '🧾 拼单省钱王特别奖' : `👑 月度消耗第 ${award.rank} 名`;
      const stats = [award.actual_cost != null && `消耗 $${award.actual_cost}`, award.tokens != null && `${award.tokens} Token`,
        award.unit_price != null && `$${award.unit_price}/1M`].filter(Boolean).join(' · ');
      const radio = dual && element('input', { type: 'radio', name: 'helper-claim', value: award.award_id,
        checked: award === selected, onchange: () => choose(award) });
      if (radio) radios.push(radio);
      return element(dual ? 'label' : 'div', { class: 'helper-claim-card' }, radio, element('strong', {}, name),
        element('b', {}, `$${award.amount}`), stats && element('small', {}, stats));
    });
    function tick() {
      const seconds = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
      const hms = [Math.floor(seconds / 3600) % 24, Math.floor(seconds / 60) % 60, seconds % 60];
      clock.data = seconds ? `7 天内领取 · 剩余 ${Math.floor(seconds / 86400)} 天 ${hms.map(n => String(n).padStart(2, '0')).join(':')}` : '领取期限已过';
      if (!seconds) { claim.disabled = true; clearInterval(view.timer); }
    }
    function defer() {
      if (!current() || view.submitting) return;
      try { sessionStorage.setItem(laterKey, '1'); } catch (_) { /* This document has consumed its prompt. */ }
      dialog.close();
    }
    async function submit() {
      if (!current() || claim.disabled || view.submitting || deadline <= Date.now()) return;
      view.submitting = claim.disabled = later.disabled = true;
      for (const radio of radios) radio.disabled = true;
      claim.textContent = '正在存入余额…';
      clearInterval(view.timer);
      const done = button('开心收下', () => dialog.close(), 'helper-claim-primary');
      try {
        const result = await request('/native/rewards/claim', 'POST', { month: selected.month, award_id: selected.award_id });
        if (!current()) return;
        if (result?.ok !== true) throw new Error();
        dialog.classList.add('is-claimed');
        dialog.replaceChildren(element('div', { class: 'helper-claim-burst', 'aria-hidden': 'true' }), icon('trophy'),
          element('b', {}, `+$${result.amount}`), title('已存入您的账户余额'),
          ...(result.forfeited_award_id ? [element('p', {}, '另一项奖励已自动放弃，双料荣誉保留。')] : []), done);
      } catch (error) {
        if (!current()) return;
        done.textContent = '关闭';
        dialog.replaceChildren(title('月度奖励'), element('p', { role: 'alert' }, error.status ? errorMessage(error) : '未能确认入账结果，请先核对余额，不要重复领取。'), done);
      } finally { view.submitting = false; }
      done.focus();
    }
    const [year, month] = first.month.split('-');
    choose(selected);
    dialog.append(icon('trophy'), title(`恭喜获得 ${year}年${Number(month)}月 月度奖励！`),
      element('time', { datetime: first.claim_expires_at }, clock));
    if (dual) dialog.append(element('p', {}, element('strong', {}, '👑×🧾 干饭省钱王！'), '奖励仅可二选一，确认领取后另一项将自动放弃。'),
      element('div', { class: 'helper-claim-options', role: 'radiogroup', 'aria-label': '选择一项奖励' }, cards));
    else dialog.append(cards[0]);
    dialog.append(claim, later);
    dialog.oncancel = event => { if (view.submitting) event.preventDefault(); else if (later.isConnected) defer(); };
    dialog.onclose = () => { clearInterval(view.timer); dialog.remove(); view.dialog = null; };
    view.dialog = dialog;
    view.timer = setInterval(tick, 1000); tick();
    document.body.append(dialog); dialog.showModal();
  }
  function formatWeekdays(weekdays) {
    const list = Array.isArray(weekdays) ? weekdays : [];
    return list.length === 7 ? '每天' : list.length ? list.map(n => DAYS[n]).filter(Boolean).join('、') : '未选择星期';
  }
  function formatScheduleWindow(start, end, tz, weekdays) {
    const overnight = end && start && end < start;
    return `${formatWeekdays(weekdays)} ${start || '23:00'} 开启、${overnight ? '次日 ' : ''}${end || '09:00'} 关闭（${tz}）`;
  }
  function renderEmailTemplate(text, user) {
    // The server only sends a balance that is a finite number; anything else previews as empty, never as 0.00.
    const balance = typeof user.balance === 'number' && Number.isFinite(user.balance) ? user.balance.toFixed(2) : '';
    return String(text || '')
      .replaceAll('{username}', user.username || user.email || '')
      .replaceAll('{email}', user.email || '')
      .replaceAll('{last_used_at}', user.last_used_at || '暂无记录')
      .replaceAll('{balance}', balance);
  }
  // A snapshot, not a local gate: the next manual test checks the upstream account again.
  function dispatchNote(text, until) {
    const end = formatMailTime(until);
    return message(text + (end ? ` 本次限制截至 ${end}（本地时间）。` : ''), 'warning');
  }
  // This panel is a sibling of the schedule form. Its preview never saves a schedule,
  // and a shared (read-only) time window doesn't prevent managing this account's test.
  function fingerprintPanel(view, id, submit, schedule, saved, switchNote) {
    const { fingerprint: initial, dispatch_block: block } = schedule;
    const path = `/accounts/${id}/fingerprint`, identity = state.observedToken;
    const summary = element('summary', {}, '定时指纹验证');
    const status = element('div', { class: 'helper-fp-status', 'aria-live': 'polite' });
    const notice = element('div', { class: 'helper-fp-notice' });
    const panel = element('details', { class: 'helper-native-fingerprint' }, summary);
    const live = () => view.current() && panel.isConnected && currentKind() === 'accounts' && token() === identity;
    const model = element('select', { class: 'input', name: 'model', required: true, disabled: true });
    const modelNote = element('div', { class: 'helper-fp-notice' });
    const modelField = field('请求模型', model);
    modelField.append(modelNote);
    const select = (name, options) => element('select', { class: 'input', name },
      options.map(([value, label]) => element('option', { value }, label)));
    const api = select('api', [['responses', 'Responses'], ['cc', 'Chat Completions'], ['message', 'Messages'], ['gemini', 'Gemini']]);
    const method = select('method', [['text', '文字指纹'], ['image', '图片指纹（需视觉能力）'], ['double', '连续两轮文字复测']]);
    const interval = select('interval_minutes', [30, 60, 120, 360, 720, 1440].map(n => [n, n === 30 ? '30 分钟' : `${n / 60} 小时`]));
    const strategies = { pessimistic: '悲观', optimistic: '乐观' };
    const strategy = select('strategy', Object.entries(strategies));
    const threshold = input('threshold', '', 'number', { min: 1, max: 100, step: 1, required: true, inputmode: 'numeric' });
    const policyNote = message('');
    const draftPolicy = () => ({ strategy: strategy.value, threshold: threshold.valueAsNumber });
    const validPolicy = item => Object.hasOwn(strategies, item.strategy) && Number.isInteger(item.threshold) && item.threshold >= 1 && item.threshold <= 100;
    const policyLabel = item => `${strategies[item.strategy]}策略 · 置信度阈值 ${item.threshold}%`;
    function policyText(item) {
      const condition = `${strategies[item.strategy]}策略：模型不符或置信度低于 ${item.threshold}% 均算异常。`;
      const action = item.strategy === 'optimistic'
        ? '前两次异常后各等 10 分钟复测，两种异常可交替，连续 3 次异常才停止整个账号的新调度。定时验证通过、无有效结果或因原站停调跳过时，计数清零，不补测。'
        : '定时验证一旦异常，立即停止整个账号的新调度。无有效结果时仅提示。';
      return condition + action + (item.method === 'double' ? '连续两轮文字复测只算一次验证。' : '');
    }
    const controls = element('div', { class: 'helper-native-shared-actions' });
    const fields = element('fieldset', { class: 'helper-native-form', hidden: true },
      element('div', { class: 'helper-native-two' }, modelField, field('接口协议', api)),
      element('div', { class: 'helper-native-two' }, field('验证方法', method), field('验证间隔', interval)),
      element('div', { class: 'helper-native-two' }, field('隔离策略', strategy), field('置信度阈值（%）', threshold)),
      policyNote, message('立即验证仅按当前填写的参数试测，不改调度、连续异常次数或复测安排。'), controls);
    const content = element('div', { class: 'helper-native-more-body' }, status, fields, notice);
    panel.append(content);
    // Keep one notice, including when opening directly from a fingerprint mark or link.
    let restriction;
    function showRestriction(note, byControls = false) {
      restriction?.remove();
      restriction = note;
      if (!note) return;
      if (!panel.open) switchNote.after(note);
      else if (byControls) notice.before(note);
      else content.prepend(note);
    }
    if (block?.reason) showRestriction(dispatchNote(`${block.reason}。原站不可调度时，Helper 不发起指纹检测。`, block.until));
    let data, busy = false, timer, cooldown;
    const primary = (text, action) => button(text, action, 'btn btn-primary btn-sm');
    const secondary = (text, action) => button(text, action, 'btn btn-secondary btn-sm');
    const time = at => formatMailTime(at) || '暂无';
    const test = secondary('立即验证', () => preview('test'));
    const enable = primary('启用定时验证', () => preview('enable'));
    function updateSelection() {
      const policy = draftPolicy(), valid = validPolicy(policy);
      threshold.setAttribute('aria-invalid', String(!valid));
      policyNote.classList.toggle('error', !valid);
      policyNote.textContent = valid ? policyText({ ...policy, method: method.value }) : '请选择隔离策略，置信度阈值须为 1 到 100 的整数。';
      enable.disabled = !valid || model.disabled || !model.value || model.selectedOptions[0]?.disabled;
      test.disabled = enable.disabled || !!cooldown;
    }
    function pauseTrial(error) {
      clearTimeout(cooldown);
      const until = performance.now() + error.retryAfter * 1000;
      const note = message(error.message, 'warning'), wait = document.createTextNode('');
      note.append(wait);
      notice.replaceChildren(note);
      fields.disabled = false;
      test.disabled = true;
      // Change only this notice's text, never a later confirmation or error.
      function tick() {
        if (!live()) return;
        const remaining = until - performance.now(), seconds = Math.ceil(remaining / 1000);
        if (seconds > 0) {
          wait.data = `请 ${seconds} 秒后再试。`;
          cooldown = setTimeout(tick, Math.ceil(remaining - (seconds - 1) * 1000));
        } else {
          cooldown = undefined;
          wait.remove();
          test.disabled = enable.disabled;
        }
      }
      tick();
      if (panel.open) note.scrollIntoView({ block: 'nearest' });
    }
    for (const picker of [model, strategy, method]) picker.addEventListener('change', updateSelection);
    threshold.addEventListener('input', updateSelection);
    async function loadModels() {
      if (!live()) return;
      modelNote.replaceChildren();
      model.disabled = true;
      model.replaceChildren(element('option', { value: '' }, '正在读取账号模型…'));
      updateSelection();
      try {
        const { items } = await request(path + '/models');
        if (!live()) return;
        if (!Array.isArray(items) || items.some(item => typeof item?.id !== 'string' || !item.id || typeof item.supported !== 'boolean')) {
          throw new Error('账号模型列表不完整。');
        }
        const saved = data.needs_reselection ? '' : data.model || data.last?.model;
        const available = items.filter(item => item.supported);
        model.replaceChildren(element('option', { value: '', disabled: true }, available.length ? '请选择模型' : '暂无可验证模型'),
          ...items.map(item => element('option', { value: item.id, disabled: !item.supported },
            item.supported ? item.id : `${item.id}（指纹库未收录）`)));
        model.value = available.some(item => item.id === saved) ? saved : '';
        model.disabled = !available.length;
        if (!available.length) modelNote.append(message(items.length ? '指纹库尚未收录该账号的模型。' : '原站未返回该账号的模型。', 'warning'));
        else if (data.model && saved && !model.value) modelNote.append(message('原模型已不可验证，请重新选择。', 'warning'));
      } catch (error) {
        if (!live()) return;
        model.replaceChildren(element('option', { value: '' }, '无法读取账号模型'));
        modelNote.append(message(errorMessage(error), 'error'));
      }
      if (model.disabled) modelNote.append(secondary('重新读取模型', loadModels));
      updateSelection();
    }
    const modeLabel = job => !job.enabled ? '未启用' : job.needs_reselection ? '已暂停' : '已启用';
    // A manual test can replace last without changing the scheduled streak or its deadline.
    const rechecking = job => job.enabled && !job.needs_reselection && !job.isolated && [1, 2].includes(job.streak);
    const skipped = job => job.enabled && !job.needs_reselection && !job.running && !job.isolated &&
      Date.parse(job.last_skip?.at) > (job.last ? Date.parse(job.last.at) : 0);
    function renderSummary(job) {
      const { last, isolated, running } = job;
      summary.textContent = `定时指纹验证 · ${modeLabel(job)}`;
      const flag = (text, tone = 'error') => summary.append(element('span', { class: 'helper-fp-flag', 'data-tone': tone }, text));
      if (isolated) flag(job.stop_unconfirmed ? '隔离中 · 停调度待确认' : '已隔离', 'failed');
      else if (rechecking(job)) flag(`连续异常 ${job.streak}/3 · ${running ? '正在验证' : '待复测'}`, 'recheck');
      else if (running) flag('正在验证', 'running');
      else if (skipped(job)) flag('最近一轮已跳过');
      else if (last?.status === 'failed') flag(`上次${last.manual ? '试测' : '验证'}未通过`, 'failed');
      else if (last?.status === 'error') flag('上次无有效结果');
      else if (job.needs_reselection) flag('请重选模型');
    }
    if (initial) renderSummary(initial);
    function resultBox(last) {
      const passed = last.status === 'passed', failed = last.status === 'failed', recheck = last.status === 'recheck';
      const source = last.manual === true ? '试测' : last.manual === false ? '定时验证' : '验证';
      const label = passed ? '通过' : failed ? '未通过' : recheck ? '异常' : '无有效结果';
      const title = `上次${source}${label}${(failed || recheck) && last.message ? ' · ' + last.message : ''}`;
      const tone = passed || failed || recheck ? last.status : 'error';
      const box = element('div', { class: 'helper-fp-result', 'data-tone': tone },
        element('div', { class: 'helper-fp-heading' }, element('strong', {}, icon(passed ? 'check' : 'alert'), title),
          element('time', {}, time(last.at))));
      if (tone === 'error' && last.message) box.append(element('p', {}, last.message));
      const details = element('dl');
      const add = (key, value) => details.append(element('dt', {}, key), element('dd', {}, value));
      add('请求模型', last.model || '未记录');
      // Only the recorded request, never the current draft (older results lack these fields).
      for (const [name, picker] of [['接口协议', api], ['验证方法', method]]) {
        const label = [...picker.options].find(option => option.value === last[picker.name])?.textContent;
        if (label) add(name, label);
      }
      if (validPolicy(last)) {
        add('当次策略', policyLabel(last));
        if (last.manual === false && last.strategy === 'optimistic' && [1, 2, 3].includes(last.streak)) {
          add('当时连续异常', `${last.streak}/3`);
        }
      }
      if (Number.isSafeInteger(last.round) && last.round > 0) add('验证轮次', `第 ${last.round} 轮`);
      if (Number.isSafeInteger(last.elapsed_ms) && last.elapsed_ms >= 0) add('耗时', `${last.elapsed_ms / 1000} 秒`);
      if (last.prediction) add('识别模型', last.prediction);
      if (Number.isFinite(last.probability)) add('识别置信度', `${+(last.probability * 100).toFixed(6)}%`);
      box.append(details);
      if (tone === 'error') box.append(element('p', {}, '无法据此判断模型是否匹配。已发出的请求仍可能计费，不会自动重试。'));
      if (last.manual) box.append(element('p', {}, '上次试测未改变账号调度、连续异常次数或复测安排。'));
      else if (failed && !data.isolated) box.append(element('p', {}, '当前未隔离此账号。'));
      return box;
    }
    function render(result) {
      if (typeof result?.enabled !== 'boolean' || typeof result.isolated !== 'boolean') throw new Error('指纹验证状态不完整。');
      const first = !data, runningChanged = data && !!data.running !== !!result.running;
      if (runningChanged || (first && initial?.running && !result.running)) saved();
      data = { strategy: 'pessimistic', threshold: 95, ...result };
      if (first) {
        api.value = result.api || 'responses'; method.value = result.method || 'text'; interval.value = result.interval_minutes || 30;
        strategy.value = data.strategy; threshold.value = data.threshold;
        loadModels();
      }
      const { enabled, isolated, resource, last, running } = data;
      renderSummary(data);
      const pending = rechecking(data);
      const named = (name, id) => (name || '未创建') + (id ? `（#${id}）` : '');
      const lines = [element('div', {}, `定时验证：${modeLabel(data)}${enabled && validPolicy(data) ? ' · ' + policyLabel(data) : ''}${pending ? '' : ' · 下次：' + time(data.next_at)}`),
        element('div', {}, `单账号分组：${named(resource?.group_name, resource?.group_id)}`),
        element('div', {}, `专用普通 Key：${named(resource?.key_name, resource?.key_id)}`)];
      status.replaceChildren();
      if (pending) status.append(message(`定时验证连续异常 ${data.streak}/3，尚未隔离。` +
        (data.rechecking ? '正在复测。' : `下次复测：${time(data.next_at)}（本地时间）。`), 'warning'));
      if (running) status.append(loadingMessage('正在验证，完成后将自动更新结果…'));
      if (isolated) status.append(message(`Helper 已隔离此账号。${data.stop_unconfirmed ? '原站停止调度尚未确认，请立即核对调度开关！' : '已确认停止新调度。'}停用验证不会解除隔离。`, 'error'));
      if (data.last_skip) {
        const text = `最近跳过：${time(data.last_skip.at)} · ${data.last_skip.message}`;
        if (skipped(data)) status.append(message(text, 'warning'));
        else lines.push(element('div', {}, text));
      }
      if (!running && last) status.append(resultBox(last));
      else if (!running) lines.push(element('div', {}, '上次：暂无验证记录'));
      if (data.alert) {
        const { status: stage, sent, total, message: note } = data.alert;
        const label = { queued: '待发送', sending: '发送中', sent: '已发送', partial: '部分发送', failed: '发送失败', needs_review: '待核对' }[stage];
        if (label) lines.push(element('div', {}, `隔离告警：${label}（${sent}/${total}）${note ? ' · ' + note : ''}`));
      }
      if (data.needs_reselection) status.append(message('旧配置的请求模型与判定模型不同，已暂停自动验证。请重新选择模型并保存定时验证。', 'warning'));
      status.append(element('div', { class: 'helper-native-summary' }, lines));
      if (resource && !resource.ready) {
        const stage = { creating_group: '测试组创建结果不明', group_created: '已创建测试组', binding_account: '账号绑定待确认',
          account_bound: '已绑定账号', creating_key: 'Key 创建结果不明', key_created: '已创建 Key', binding_key: 'Key 绑定待确认',
          disabling_key: 'Key 停用待确认', key_disabled: '未绑定的 Key 已停用', repair_pending: '专用 Key 修复结果待核对' }[resource.stage];
        status.append(message(`资源尚未就绪（${stage || '待核对'}）。请先核对原站的分组和 Key，切勿重复创建。`, 'warning'));
      }
      fields.hidden = false;
      controls.replaceChildren();
      if (!running && !isolated) {
        enable.textContent = enabled ? '更新定时验证' : resource?.ready ? '启用定时验证' : '创建专属测试组并启用';
        controls.append(test, enable);
      }
      if (!running && resource?.key_id && resource.group_id) {
        controls.append(secondary('检查测试资源', () => load('/resources/check')));
      }
      if (enabled) controls.append(secondary('停用验证', () => confirmChange('disable')));
      if (isolated) controls.append(secondary('解除隔离', () => confirmChange('release')));
      if (panel.open && runningChanged) summary.scrollIntoView({ block: 'start' });
    }
    function poll() {
      clearTimeout(timer);
      if (live() && panel.open && data?.running && !busy && !notice.childElementCount) {
        timer = setTimeout(() => { if (document.hidden) poll(); else load(); }, 5000);
      }
    }
    async function load(operation = '', body) {
      if (!live() || busy || (!operation && !panel.open)) return;
      busy = fields.disabled = true;
      let rejected = false;
      clearTimeout(timer);
      notice.replaceChildren(loadingMessage(operation ? '正在提交，请勿重复操作…' : '正在读取指纹验证状态…'));
      try {
        let result = await request(path + operation, operation ? 'POST' : 'GET', body);
        if (!live()) return;
        if (operation === '/resources/check') {
          fields.disabled = false;
          if (!result?.message || typeof result.message !== 'string') throw new Error('测试资源检查结果不完整。');
          notice.replaceChildren(message(result.message, result.action || !result.ok ? 'warning' : 'success'));
          if (['activate', 'bind', 'bind_activate', 'replace', 'reconcile'].includes(result.action)) {
            const label = result.action === 'reconcile' ? '核对修复结果' : '修复专用 Key';
            notice.append(secondary(label, () => load('/resources/preview', { action: result.action })));
          }
          if (panel.open) notice.scrollIntoView({ block: 'nearest' });
          return;
        }
        if (operation === '/resources/preview') {
          if (!result?.token || result.action !== body.action || typeof result.message !== 'string' || !result.message) {
            throw new Error('修复预览不完整，请重新检查测试资源。');
          }
          const label = result.action === 'reconcile' ? '确认更新登记' : '确认修复专用 Key';
          confirmBox(label, [`账号 #${id}`, result.message, '请勿同时在原站编辑这些资源。'],
            () => load('/resources/confirm', { token: result.token }));
          if (panel.open) notice.scrollIntoView({ block: 'nearest' });
          return;
        }
        if (operation === '/preview') {
          if (!result?.token || typeof result.ready !== 'boolean' || !Array.isArray(result.original_groups) ||
              !result.group_name || !result.key_name || result.requests !== (body.method === 'double' ? 6 : 3)) {
            throw new Error('预览信息不完整，请重新预览。');
          }
          // A test preview rechecked dispatch; enabling a plan did not.
          if (body.action === 'test') showRestriction(null);
          if (body.action !== 'test' || !result.ready) return showPreview(result, body);
          // Keep the same busy lock and single-use token through both requests.
          if (!panel.open) { notice.replaceChildren(); fields.disabled = false; return; }
          operation = '/confirm';
          result = await request(path + operation, 'POST', { token: result.token });
          if (!live()) return;
        }
        notice.replaceChildren();
        const previousResource = data?.resource;
        render(result);
        fields.disabled = false;
        if (operation === '/resources/confirm') {
          notice.append(message('专用 Key 已核对并更新，未发起试测。', 'success'));
          if (!previousResource?.ready || previousResource.key_id !== result.resource?.key_id) {
            clearResources(); scheduleScan();
          }
        } else if (operation && !result.running) notice.append(message('指纹验证设置已更新。', 'success'));
      } catch (error) {
        if (error.code === 'probe_rate_limited') {
          rejected = true;
          if (live()) pauseTrial(error);
          return;
        }
        if (!live()) return;
        if (error.code === 'dispatch_paused' && (operation === '/preview' || operation === '/confirm')) {
          rejected = true;
          fields.disabled = false;
          notice.replaceChildren();
          showRestriction(dispatchNote(errorMessage(error), error.until), true);
          if (panel.open) restriction.scrollIntoView({ block: 'nearest' });
          return;
        }
        if (operation.startsWith('/resources/') || error.code === 'resource_issue') {
          fields.disabled = false;
          const uncertain = operation === '/resources/confirm' && (!error.status || error.status >= 500);
          if (error.code === 'resource_issue' && body?.action === 'test') showRestriction(null);
          notice.replaceChildren(message(uncertain ? '修复结果待核对，请检查测试资源，勿重复提交。' : errorMessage(error), 'error'));
          if (!data?.resource?.key_id) notice.append(secondary('重新读取状态', () => load()));
          if (panel.open) notice.scrollIntoView({ block: 'nearest' });
          return;
        }
        const unknown = operation && operation !== '/preview' && (!error.status || error.status >= 500);
        notice.replaceChildren(message(unknown ? '无法确认操作结果，请先重新读取状态并核对资源，勿重复提交。' : errorMessage(error), 'error'),
          secondary('重新读取状态', () => load()));
        if (operation === '/preview') fields.disabled = false;
      } finally {
        if (['/confirm', '/disable', '/release'].includes(operation) && !rejected) saved();
        busy = false; poll();
      }
    }
    function preview(action) {
      const policy = draftPolicy();
      if (fields.disabled || (action === 'test' && cooldown) || model.disabled || !model.value || model.selectedOptions[0].disabled || !validPolicy(policy)) return;
      load('/preview', { model: model.value, api: api.value,
        method: method.value, interval_minutes: Number(interval.value), ...policy, action });
    }
    function confirmBox(label, lines, action) {
      fields.disabled = true;
      clearTimeout(timer);
      const back = secondary('返回修改', () => { notice.replaceChildren(); fields.disabled = false; poll(); });
      notice.replaceChildren(element('div', { class: 'helper-native-shared' }, lines.map(text => element('p', {}, text)),
        element('div', { class: 'helper-native-shared-actions' }, back, primary(label, action))));
      back.focus();
    }
    function showPreview(result, settings) {
      const test = settings.action === 'test';
      const extra = !test && settings.strategy === 'optimistic'
        ? `异常时最多额外复测 2 次，每次都是完整验证，最多发出 ${result.requests} 次模型请求，含首次共计最多 ${result.requests * 3} 次请求。` : '';
      confirmBox(test ? '创建测试资源并验证' : '确认启用定时验证', [
        `账号 #${id} · ${settings.model} · ${method.selectedOptions[0].textContent} · ${api.selectedOptions[0].textContent}`,
        `保留原分组：${result.original_groups.map(n => '#' + n).join('、') || '无'}。${result.ready ? '复用' : '准备'}专属测试组「${result.group_name}」和普通 Key「${result.key_name}」。请勿同时在原站编辑此账号。`,
        `${test ? '仅本次' : `每 ${settings.interval_minutes} 分钟验证一次，每次`}最多发出 ${result.requests} 次模型请求，消耗真实额度并占用账号并发。${extra}`,
        test ? `${policyLabel(settings)}。本次只显示试测结果，不改变定时设置、账号调度、连续异常次数或复测安排。` : policyText(settings) + '隔离后需手动解除。',
      ], () => load('/confirm', { token: result.token }));
    }
    function confirmChange(action) {
      const release = action === 'release';
      confirmBox(release ? '确认解除隔离' : '确认停用验证', [release
        ? `解除账号 #${id} 的隔离后按原启停时段恢复调度，可能立即接收请求。`
        : '停用定时验证会保留测试组和 Key，不会解除已有隔离。'], () => load('/' + action));
    }
    panel.addEventListener('toggle', () => {
      submit.textContent = panel.open ? '保存启停时段' : '保存设置';
      if (restriction) showRestriction(restriction);
      if (panel.open && !data) load(); else poll();
    });
    view.dialog.addEventListener('close', () => { clearTimeout(timer); clearTimeout(cooldown); }, { once: true });
    return panel;
  }
  async function readSchedule(id, signal) {
    const data = await request(`/accounts/${id}/schedule`, 'GET', undefined, signal);
    if (data?.account_id !== Number(id) || typeof data.schedulable !== 'boolean') throw new Error('账号身份或状态响应不完整，已停止操作。');
    return data;
  }
  // The fragment is only an address, never authority. A target can be on a different list page.
  // Keep the intent across SPA bootstrap and duplicate history events, but not an identity change.
  let fingerprintLink = null;
  function fingerprintTarget() {
    return currentKind() === 'accounts' ? validID(location.hash.match(/^#helper-fingerprint-([1-9]\d*)$/)?.[1]) : null;
  }
  function syncFingerprintLink() {
    const id = fingerprintTarget();
    if ((fingerprintLink?.id ?? null) === id) return true;
    fingerprintLink?.controller?.abort();
    fingerprintLink = id ? { id, handled: false } : null;
    return false;
  }
  async function openFingerprintLink() {
    const link = fingerprintLink;
    if (!link || link.handled || state.dialog) return;
    link.handled = true;
    const generation = state.generation, identity = state.observedToken;
    link.controller = new AbortController();
    try {
      const data = await readSchedule(link.id, link.controller.signal);
      if (link === fingerprintLink && link.id === fingerprintTarget() && state.phase === 'ready'
          && generation === state.generation && token() === identity) accountDialog(link.id, true, data);
    } catch (_) { /* No verified account: leave the native list and its normal retry path intact. */ }
  }
  async function accountDialog(id, expand = false, verified = null) {
    const view = openDialog('账号定时调度');
    // The row is read again after a save under the identity that opened this dialog, and no other.
    const key = state.key, saved = () => { if (state.key === key) recheckPlan(id); };
    try {
      const data = verified || await readSchedule(id);
      if (!view.current() || currentKind() !== 'accounts' || token() !== state.observedToken) return;
      const accountLabel = data.account_name || `账号 #${id}`;
      view.heading.textContent = `账号定时 · ${data.account_name || `#${id}`}`;
      const readOnly = data.read_only === true || !!data.conflict;
      const defaultZone = state.status.timezone || 'Asia/Shanghai';
      const availableSchedules = Array.isArray(data.available_schedules) ? data.available_schedules : [];
      const enabledSchedules = availableSchedules.filter(item => item && item.enabled);
      const shared = data.shared_schedule && typeof data.shared_schedule === 'object' ? data.shared_schedule : null;
      const useRule = input('mode', 'rule', 'radio', { checked: data.mode === 'rule', disabled: readOnly || !enabledSchedules.length });
      const windowed = input('mode', 'window', 'radio', { checked: data.mode === 'window', disabled: readOnly });
      const allDay = input('mode', 'all_day', 'radio', { checked: data.mode !== 'window' && data.mode !== 'rule', disabled: readOnly });
      const ruleSelect = element('select', { class: 'input', name: 'schedule_id', 'aria-label': '已有时段规则' },
        availableSchedules.length
          ? availableSchedules.map(item => element('option', {
            value: String(item.id),
            disabled: !item.enabled,
            selected: shared ? item.id === shared.id : (enabledSchedules[0] && item.id === enabledSchedules[0].id),
          }, `${item.name}（${item.start}–${item.end}${item.enabled ? '' : ' · 未启用'}）`))
          : [element('option', { value: '', disabled: true, selected: true }, '暂无可用时段规则')]);
      const rulePreview = element('p', { class: 'helper-native-summary', 'data-helper-rule-preview': 'true', role: 'status' });
      const start = input('start', data.start || '23:00', 'time', { required: true });
      const end = input('end', data.end || '09:00', 'time', { required: true });
      const ruleName = input('name', typeof data.name === 'string' ? data.name : '', 'text', { maxlength: 100, placeholder: `账号 #${id} 定时调度` });
      const zone = input('timezone', data.timezone || defaultZone, 'text', { required: true });
      const weekdays = element('div', { class: 'helper-native-weekdays' }, DAYS.map((day, n) => element('label', {}, input('weekdays', String(n), 'checkbox', { checked: (data.weekdays || [0, 1, 2, 3, 4, 5, 6]).includes(n) }), day)));
      const summary = element('p', { class: 'helper-native-summary', 'data-helper-schedule-summary': 'true', role: 'status' });
      const allDayPreview = element('p', { class: 'helper-native-summary', 'data-helper-allday-preview': 'true', role: 'status' });
      const updateRulePreview = () => {
        const chosen = availableSchedules.find(item => String(item.id) === ruleSelect.value && item.enabled);
        if (!chosen) {
          rulePreview.textContent = '暂无已启用的时段规则，请先在 Helper 管理台「账号与分组 → 启停时段」创建并启用。';
          return;
        }
        const actionText = chosen.in_window_now ? '开启调度' : '关闭调度';
        rulePreview.textContent = `预览：将 ${accountLabel}（#${id}）加入「${chosen.name}」（${formatScheduleWindow(chosen.start, chosen.end, chosen.timezone || defaultZone, chosen.weekdays)}，当前共 ${chosen.account_count || 0} 个账号），保存后当前将设为${actionText}。不会修改规则内的其他账号。`;
      };
      const updateSummary = () => {
        const selectedDays = [...weekdays.querySelectorAll('input:checked')].map(control => Number(control.value));
        const tz = zone.value.trim() || defaultZone;
        summary.textContent = `${accountLabel} ${formatScheduleWindow(start.value || '23:00', end.value || '09:00', tz, selectedDays)}`;
      };
      const updateAllDayPreview = () => {
        allDayPreview.textContent = `预览：保存后将把 ${accountLabel}（#${id}）设为开启调度${data.managed ? '，并移除本账号的独立定时计划' : ''}。`;
      };
      const ruleFields = element('div', { class: 'helper-native-window' },
        field('选择已有时段规则', ruleSelect, '规则在 Helper 管理台「账号与分组 → 启停时段」中维护，仅可应用已启用的规则。'),
        rulePreview);
      const moreSettings = element('details', { class: 'helper-native-more' },
        element('summary', {}, '更多设置'),
        element('div', { class: 'helper-native-more-body' },
          field('规则名称', ruleName),
          field('开启日期', weekdays, '日期按开启时间所属日计算。'),
          field('时区', zone, '默认使用当前配置的时区。')));
      const windowFields = element('div', { class: 'helper-native-window' },
        element('div', { class: 'helper-native-two' }, field('开启时间', start), field('关闭时间', end)),
        summary,
        moreSettings,
        message('保存后按所选时段接管账号调度：窗口内开启，窗口外关闭。'));
      const feedback = message('', 'error'); feedback.hidden = true;
      const formId = 'helper-native-account-form';
      const submit = element('button', { type: 'submit', form: formId, class: 'btn btn-primary', disabled: readOnly }, '保存设置');
      const form = element('form', { id: formId, class: 'helper-native-form' });
      let sharedCard = null;
      if (shared) {
        const otherCount = Number(shared.other_account_count) || 0;
        const removePreview = otherCount > 0
          ? `移出预览：仅把 ${accountLabel}（#${id}）从「${shared.name}」移出并设为开启调度，其余 ${otherCount} 个账号保持不变。`
          : `移出预览：将把 ${accountLabel}（#${id}）从「${shared.name}」移出并设为开启调度；移除后该规则将自动停用。`;
        const removeButton = button('仅将此账号移出规则并改为全天', async () => {
          removeButton.disabled = true; feedback.hidden = true;
          try {
            await request(`/accounts/${id}/schedule`, 'PUT', { mode: 'all_day', remove_from_schedule_id: shared.id });
            if (!view.current()) return;
            view.body.replaceChildren(message(`已将 ${accountLabel} 从「${shared.name}」移出并设为全天运行。原生列表将在下次刷新时同步。`, 'success'));
            view.footer.replaceChildren(button('关闭', closeDialog));
          } catch (error) {
            if (view.current()) { feedback.textContent = errorMessage(error); feedback.hidden = false; removeButton.disabled = false; }
          } finally { saved(); }
        }, 'btn btn-secondary btn-sm');
        sharedCard = element('div', { class: 'helper-native-shared', 'data-helper-shared-schedule': String(shared.id) },
          element('div', { class: 'helper-native-shared-title' }, `当前所属规则：${shared.name}`),
          message(`规则时段：${formatScheduleWindow(shared.start, shared.end, shared.timezone || defaultZone, shared.weekdays)}（当前${shared.in_window_now ? '处于开启时段' : '处于关闭时段'}）。`),
          message(`为避免影响同一规则下的其他账号，此处不直接修改该规则。${removePreview}`),
          element('div', { class: 'helper-native-shared-actions' }, removeButton));
      }
      const updateMode = () => {
        ruleFields.hidden = !useRule.checked;
        windowFields.hidden = !windowed.checked;
        allDayPreview.hidden = readOnly || !allDay.checked;
        ruleSelect.disabled = readOnly || !useRule.checked || !enabledSchedules.length;
        for (const control of windowFields.querySelectorAll('input')) control.disabled = readOnly || !windowed.checked;
        submit.disabled = readOnly || (useRule.checked && !enabledSchedules.length);
        updateRulePreview(); updateSummary(); updateAllDayPreview();
      };
      useRule.addEventListener('change', updateMode); allDay.addEventListener('change', updateMode); windowed.addEventListener('change', updateMode);
      ruleSelect.addEventListener('change', updateRulePreview);
      start.addEventListener('input', updateSummary); end.addEventListener('input', updateSummary);
      zone.addEventListener('input', updateSummary); weekdays.addEventListener('change', updateSummary);
      updateMode();
      const switchNote = message(`账号 #${id} · 打开时原站调度开关：${data.schedulable ? '开启' : '关闭'}。实际能否调度由原站决定。`);
      form.append(...[switchNote,
        data.conflict ? message(data.conflict, 'warning') : null,
        sharedCard,
        data.last_error ? message(`最近执行错误：${data.last_error}，请检查执行记录。`, 'warning') : null,
        element('div', { class: 'helper-native-mode' },
          element('label', {}, useRule, enabledSchedules.length ? '应用已有时段规则' : '应用已有时段规则（暂无启用规则）'),
          element('label', {}, windowed, '自定义此账号时段'),
          element('label', {}, allDay, data.managed ? '全天运行' : '全天（未接管）')),
        message('全天模式默认不创建定时计划，保留原生手动开关。只有明确保存时，才会开启参与调度并移除本账号由助手接管的定时计划。'),
        ruleFields, windowFields, allDayPreview, feedback].filter(Boolean));
      form.addEventListener('submit', async event => {
        event.preventDefault(); if (readOnly) return;
        let value;
        if (useRule.checked) {
          const scheduleId = Number(ruleSelect.value);
          const chosen = enabledSchedules.find(item => item.id === scheduleId);
          if (!chosen) { feedback.textContent = '请选择一条已启用的时段规则。'; feedback.hidden = false; return; }
          value = { mode: 'rule', schedule_id: chosen.id };
        } else if (windowed.checked) {
          const trimmedName = ruleName.value.trim();
          value = { mode: 'window', ...(trimmedName ? { name: trimmedName } : {}), start: start.value, end: end.value, timezone: zone.value.trim() || defaultZone, weekdays: [...weekdays.querySelectorAll('input:checked')].map(control => Number(control.value)) };
        } else {
          value = { mode: 'all_day' };
        }
        feedback.hidden = true;
        if (value.mode === 'window' && !value.weekdays.length) { feedback.textContent = '请至少选择一个开启日期。'; feedback.hidden = false; return; }
        submit.disabled = true;
        try {
          await request(`/accounts/${id}/schedule`, 'PUT', value);
          if (!view.current()) return;
          view.body.replaceChildren(message('设置已保存。原生列表的调度状态将在下次刷新时同步。', 'success'));
          view.footer.replaceChildren(button('关闭', closeDialog));
        } catch (error) { if (view.current()) { feedback.textContent = errorMessage(error); feedback.hidden = false; } }
        finally { submit.disabled = readOnly || (useRule.checked && !enabledSchedules.length); saved(); }
      });
      const panel = fingerprintPanel(view, id, submit, data, saved, switchNote);
      view.body.replaceChildren(form, panel);
      view.footer.replaceChildren(button('取消', closeDialog), submit);
      if (expand) {
        panel.open = true;
        panel.querySelector('summary').focus();
        panel.scrollIntoView({ block: 'start' });
      }
    } catch (error) { if (view.current()) { view.body.replaceChildren(message(errorMessage(error), 'error')); view.footer.replaceChildren(button('关闭', closeDialog)); } }
  }
  async function userDialog(id) {
    const view = openDialog('发送邮件');
    const key = state.key, saved = () => { if (state.key === key) recheckUserMail(id); };
    try {
      const user = await request(`/users/${id}`);
      if (!view.current()) return;
      if (String(user.id) !== id || typeof user.email !== 'string' || !user.email) throw new Error('用户身份或邮箱响应不完整，已停止操作。');
      view.heading.textContent = `发送邮件 · 用户 #${id}`;
      const templates = Array.isArray(user.templates) && user.templates.length ? user.templates : DEFAULT_TEMPLATES;
      const subject = input('subject', '', 'text', { required: true, maxlength: 200 });
      const body = element('textarea', { class: 'input', name: 'body', rows: '6', required: true, maxlength: '20000' });
      const template = element('select', { class: 'input', name: 'template', 'aria-label': '邮件模板' }, [
        element('option', { value: 'custom' }, '自定义邮件'),
        ...templates.map(item => element('option', { value: String(item.id) }, `${item.name}${item.builtin ? '（内置）' : '（规则模板）'}`)),
      ]);
      const previewSubject = element('div', {});
      const previewBody = element('pre', { class: 'helper-native-preview-body' });
      const updatePreview = () => {
        previewSubject.textContent = `主题：${subject.value.trim() || '（未填写）'}`;
        previewBody.textContent = body.value.trim() || '（未填写）';
      };
      template.addEventListener('change', () => {
        if (template.value === 'custom') { updatePreview(); return; }
        const chosen = templates.find(item => String(item.id) === template.value || String(item.id) === `builtin:${template.value}`);
        if (chosen) {
          subject.value = renderEmailTemplate(chosen.subject, user);
          body.value = renderEmailTemplate(chosen.body, user);
          updatePreview();
        }
      });
      subject.addEventListener('input', updatePreview);
      body.addEventListener('input', updatePreview);
      updatePreview();
      const previewBox = element('div', { class: 'helper-native-preview', 'data-helper-email-preview': 'true' },
        element('div', { class: 'helper-native-preview-title' }, '发送前预览'),
        element('div', {}, `收件人：${user.email}（用户 #${id}${user.username ? ` · ${user.username}` : ''}）`),
        previewSubject,
        previewBody);
      const feedback = message('', 'error'); feedback.hidden = true;
      const formId = 'helper-native-user-form';
      const submit = element('button', { class: 'btn btn-primary', type: 'submit', form: formId, disabled: !state.status.mail_configured }, '发送邮件');
      const form = element('form', { id: formId, class: 'helper-native-form' },
        element('div', { class: 'helper-native-recipient' }, element('strong', {}, user.email), element('span', {}, `用户 #${id}${user.username ? ` · ${user.username}` : ''}`)),
        message('仅向当前选中的用户发信，不批量发送、不自动修改用户状态。'),
        !state.status.mail_configured ? message('邮件服务尚未就绪：请在 Helper 管理台「用户运营 → 邮件服务」确认 sub2api 的 SMTP 设置并填写 SMTP 密码' + (state.status.mail_problem_text ? `。${state.status.mail_problem_text}` : ''), 'warning') : null,
        field('邮件模板', template, '选择模板发信后，这个用户的行会标成该模板设置的颜色；自定义邮件不标色。模板与颜色可在 Helper 管理台「用户运营 → 邮件管理」中设置。'),
        field('主题', subject),
        field('正文', body, '以纯文本邮件发送。'),
        previewBox,
        feedback);
      form.addEventListener('submit', async event => {
        event.preventDefault(); if (!state.status.mail_configured) return;
        submit.disabled = true; feedback.hidden = true;
        let sent = false;
        try {
          await request(`/users/${id}/email`, 'POST', { subject: subject.value, body: body.value, ...(template.value === 'custom' ? {} : { template_id: template.value }) });
          sent = true;
          if (!view.current()) return;
          view.body.replaceChildren(message(`邮件已发送给用户 #${id}。`, 'success'));
          view.footer.replaceChildren(button('关闭', closeDialog));
        } catch (error) { if (view.current()) { feedback.textContent = errorMessage(error); feedback.hidden = false; } }
        finally { submit.disabled = !state.status.mail_configured; if (sent) saved(); }
      });
      view.body.replaceChildren(form); view.footer.replaceChildren(button('取消', closeDialog), submit);
    } catch (error) { if (view.current()) { view.body.replaceChildren(message(errorMessage(error), 'error')); view.footer.replaceChildren(button('关闭', closeDialog)); } }
  }
  // guide-steps.js resolves built-ins. Cache uploads only within one editor so typing in
  // the live preview doesn't re-fetch the same screenshot on every keystroke.
  const HEX_IMAGE = /^[0-9a-f]{32}$/;
  function guideImageSrc(loadPath, preview = false) {
    const sources = new Map();
    return async id => {
      if (!HEX_IMAGE.test(id)) throw new Error('图片引用无效');
      if (sources.has(id)) return sources.get(id);
      const pending = request(`${loadPath}/images/${id}`);
      if (preview) sources.set(id, pending);
      try { return await pending; }
      catch (error) { sources.delete(id); throw error; }
    };
  }
  async function guideDialog(id) {
    const credential = token();
    const view = openDialog(`编辑接入指南 · 分组 #${id}`);
    const current = () => view.current() && currentKind() === 'groups' && token() === credential;
    const path = `/native/groups/${id}/key-guide`;
    try {
      const data = await request(path);
      if (!current()) return;
      if (!data || typeof data.text !== 'string') throw new Error('指南响应不完整，请重新打开。');
      const editor = window.helperKeyGuideUI?.edit;
      if (typeof editor !== 'function') throw new Error('接入指南编辑器未能加载，请刷新页面后重试。');
      let sending = null, imagesBusy = 0;
      // One write at a time. What is resolved is what the server kept; a saved dialog closes as before.
      const save = value => {
        if (sending) return sending;
        if (!current()) return Promise.reject(new Error('对话框已关闭，未保存。'));
        if (imagesBusy > 0) return Promise.reject(new Error('图片还在上传，请稍后保存。'));
        sending = request(path, 'PUT', value)
          .then(saved => { if (current()) closeDialog(); return saved; })
          .finally(() => { sending = null; });
        return sending;
      };
      // The picture steps' server side. Uploads go as the file itself; reads answer a data URL,
      // and every one of them is re-checked against the dialog it started in.
      const io = {
        load: guideImageSrc(path, true),
        upload: async file => {
          const answer = await request(`${path}/images`, 'POST', file);
          if (!current()) throw new Error('对话框已关闭，上传未保存。');
          const image = typeof answer?.id === 'string' && HEX_IMAGE.test(answer.id) ? answer.id : '';
          if (!image) throw new Error('图片上传响应不完整，请重试。');
          return { id: image };
        },
        busy: delta => { imagesBusy = Math.max(0, imagesBusy + (Number(delta) || 0)); },
        error: () => {}, // the editor's own area already shows the message text
        current,
      };
      await editor(view, data, save, current, io);
    } catch (error) {
      if (current()) { view.body.replaceChildren(message(errorMessage(error), 'error')); view.footer.replaceChildren(button('关闭', closeDialog)); }
    }
  }
  function mobileInfo(card) {
    const field = card.querySelector('[data-field="id"]');
    if (!field || !visible(field) || field.children.length !== 2) return null;
    // This is the dedicated native ID cell, never an email/name or row position.
    const value = field.children[1].textContent.trim().match(/^#?([1-9][0-9]*)$/)?.[1];
    const id = validID(value);
    const content = field.parentElement, actions = content?.lastElementChild;
    if (!id || !actions || actions.hasAttribute('data-field') || actions === field) return null;
    const group = actions.querySelector(':scope > div');
    return group?.querySelector('button:not([data-helper-native-action], [data-helper-plan])') ? { row: card, group, id, mobile: true } : null;
  }
  function rows() {
    const result = [];
    for (const row of document.querySelectorAll(`${TABLE} .table-wrapper > table > tbody > tr[data-row-id]`)) {
      const id = validID(row.dataset.rowId), group = row.querySelector(':scope > td:last-child > div');
      if (id && visible(row) && group?.querySelector('button:not([data-helper-native-action], [data-helper-plan])')) result.push({ row, group, id, mobile: false });
    }
    for (const field of document.querySelectorAll(`${TABLE} [data-field="id"]`)) {
      const card = field.parentElement?.parentElement;
      if (!card) continue;
      const info = mobileInfo(card); if (info) result.push(info);
    }
    return result;
  }
  function currentRowID(control) {
    const row = control.closest('tr[data-row-id]');
    if (row) return visible(row) ? validID(row.dataset.rowId) : null;
    const card = control.closest('[data-helper-native-card]');
    return card ? mobileInfo(card)?.id || null : null;
  }
  function guideRowID(row, id) {
    // DataTable can fall back to the row index if its ID is missing. Only in that
    // ambiguous case, corroborate the value using the visible native ID column.
    if (!row.matches('tr[data-index]') || row.dataset.index !== id) return id;
    const labels = currentKind() === 'accounts' ? ['ID', '账号ID', 'Account ID'] : ['ID'];
    const cell = columnCell(row, labels);
    return cell && (currentKind() !== 'accounts' || visible(cell)) && cell.textContent.trim() === `#${id}` ? id : null;
  }
  function columnCell(row, labels) {
    const headers = [...(row.closest('table')?.tHead?.rows[0]?.cells || [])];
    const matching = headers.filter(h => labels.includes(h.textContent.trim()));
    return matching.length === 1 ? row.cells[matching[0].cellIndex] : null;
  }
  function guideAnchor(group, kind) {
    if (kind === 'groups') {
      const marker = group.querySelector(':scope > button[data-testid="group-rate-multipliers"]');
      if (marker) return marker;
      // Simple mode omits the group-only rate button. Require the native group filter as well as Edit.
      if (!group.closest('.table-page-layout')?.querySelector('input[placeholder="搜索分组..."], input[placeholder="Search groups..."]')) return null;
    }
    const label = kind === 'groups' ? /^(编辑|Edit)$/ : /^(使用密钥|Use Key)$/;
    const matches = [...group.querySelectorAll(':scope > button:not([data-helper-native-action])')]
      .filter(b => label.test(b.textContent.trim()));
    return matches.length === 1 ? matches[0] : null;
  }
  const actions = {
    accounts: ['定时', '账号定时设置', 'clock', accountDialog],
    users: ['邮件', '给此用户发送邮件', 'mail', userDialog],
    groups: ['编辑接入指南', '编辑接入指南', 'book', guideDialog],
  };
  function inject(info, kind) {
    if (!actions[kind]) return;
    if (info.mobile) info.row.setAttribute('data-helper-native-card', 'true');
    // A group's guide button sits next to the native Edit button; without that anchor nothing is added.
    const anchored = id => guideRowID(info.row, id) && guideAnchor(info.group, kind);
    let action = info.group.querySelector(`[data-helper-native-action="${kind}"]`);
    if (kind === 'groups' && !anchored(info.id)) { action?.remove(); return; }
    if (action) return;
    const [label, title, glyph, open] = actions[kind];
    action = element('button', { type: 'button', class: BUTTON, 'data-helper-native-action': kind, 'aria-label': title, title }, icon(glyph), element('span', { class: 'text-xs' }, label));
    action.addEventListener('click', event => {
      event.preventDefault(); event.stopPropagation();
      if (currentKind() !== kind || state.phase !== 'ready' || !token() || token() !== state.observedToken) return;
      // A reused row is checked and opened by the ID it shows now, never by the one it was drawn with.
      const id = kind === 'accounts' ? rowPlanID(action) : currentRowID(action);
      if (id && (kind !== 'groups' || anchored(id))) open(id);
      else if (kind === 'accounts') {
        const view = openDialog('无法确认账号 ID');
        view.body.replaceChildren(message('请在原站列设置中显示 ID，刷新列表后再设置定时。', 'warning'));
        view.footer.replaceChildren(button('关闭', closeDialog));
      }
    });
    info.group.append(action);
  }
  function updateMobileHint(kind, availableRows) {
    const previous = [...document.querySelectorAll('[data-helper-native-mobile-hint]')];
    const fields = kind && state.phase === 'ready' && !availableRows.length
      ? [...document.querySelectorAll(`${TABLE} [data-field]`)].filter(visible) : [];
    const container = fields[0]?.closest('.table-scroll-container');
    if (!container) { for (const hint of previous) hint.remove(); return; }
    const text = fields.some(field => field.dataset.field === 'id')
      ? '当前 ID 格式不兼容，助手未添加行操作。'
      : (kind === 'keys' || kind === 'groups' ? '在列设置中显示 ID 后，可使用接入指南。' : '在列设置中显示 ID 后，可使用邮件或定时按钮。');
    let hint = previous.find(node => node.parentElement === container);
    if (!hint) { hint = element('p', { class: 'helper-native-message px-4 py-3', 'data-helper-native-mobile-hint': 'true', role: 'status' }, text); container.prepend(hint); }
    else if (hint.textContent !== text) hint.textContent = text;
    for (const old of previous) if (old !== hint) old.remove();
  }
  // Fingerprint resources are a list preference, not an access check. Only the
  // administrator's verified IDs may be folded. Neither names nor key text identify rows.
  let resources = null;
  const FOLDED = 'data-helper-fp-folded';
  function clearResourcePage(view) {
    for (const node of view.folded) node.removeAttribute(FOLDED);
    view.folded.clear();
    view.bar.remove(); view.page = null; view.expanded = false; view.interrupted = false;
    restoreAll(view);
  }
  function clearResources() {
    if (!resources) return;
    resources.controller.abort(); clearResourcePage(resources); resources = null;
  }
  function scanResources(kind, credential) {
    if (!credential || !['accounts', 'keys', 'groups'].includes(kind) || pageHidden) return clearResources();
    if (resources?.kind !== kind) clearResources();
    if (!resources) {
      const toggle = button('', () => { view.expanded = !view.expanded; view.interrupted = false; scheduleScan(); }, 'btn btn-secondary btn-sm');
      const note = message('');
      const view = resources = { kind, toggle, note, controller: new AbortController(), ids: new Map(), folded: new Set(),
        bar: element('div', { class: 'helper-fp-bar' }, toggle, note) };
      request('/native/fingerprint-resources', 'GET', undefined, view.controller.signal).then(data => {
        if (resources !== view || currentKind() !== kind || token() !== credential || !Array.isArray(data?.items)) return;
        for (const item of data.items) {
          // Another administrator can see the group but doesn't own its Key.
          const target = kind === 'accounts' ? item?.account_id : kind === 'keys' ? item?.key_id : item?.group_id;
          if ([target, item?.account_id, item?.group_id].every(n => Number.isSafeInteger(n) && n > 0)) view.ids.set(String(target), item.group_id);
        }
        scheduleScan();
      }).catch(() => { /* Non-admin /keys and older helpers retain the official list. */ });
    }
    if (resources.ids.size) drawResources(resources);
  }
  function resourceRowID(row) {
    if (row.matches('tr')) return guideRowID(row, validID(row.dataset.rowId));
    const field = row.querySelector(':scope > div > [data-field="id"]');
    if (field?.children.length !== 2 || field.closest('[hidden], [aria-hidden="true"]') || (!row.hasAttribute(FOLDED) && !visible(field))) return null;
    return validID(field.lastElementChild.textContent.trim().match(/^#?([1-9]\d*)$/)?.[1]);
  }
  function resourcePage(view) {
    const roots = [...document.querySelectorAll(TABLE)].filter(visible);
    if (roots.length !== 1) return null;
    const root = roots[0];
    const table = root.querySelector('.table-wrapper > table');
    const desktop = table && visible(table);
    const cards = !desktop && root.querySelector('[data-field]')?.parentElement?.parentElement?.parentElement;
    if (!desktop && !cards) return null;
    const list = desktop ? [...(table.tBodies[0]?.rows || [])] : [...cards.children].filter(n => n.querySelector('[data-field]'));
    if (!list.length || (desktop && !list.some(row => row.matches('[data-row-id], [data-index]') || row.querySelector('[data-test="select-row"]')))) return null;
    const entries = list.map(row => ({ row, id: resourceRowID(row) }));
    const ids = entries.map(e => e.id);
    const page = { root, signature: `${desktop ? 'table' : 'cards'}:${ids.join(',')}`, entries, matches: [] };
    if (view.kind === 'accounts') {
      // v0.2.33's GroupBadge usually omits the ID. Leave that badge intact;
      // never fall back to its label or touch the account editor's selections.
      for (const { row, id } of entries) {
        const group = view.ids.get(id);
        if (group) page.matches.push(...row.querySelectorAll(`.relative.max-w-56 > .flex.flex-wrap > span[data-group-id="${group}"]`));
      }
      return page;
    }
    if (desktop && (list.length > 100 || list.some((row, i) => row.hasAttribute('aria-hidden') ||
        (row.hasAttribute('data-index') && row.dataset.index !== String(i))))) page.warning = '列表使用虚拟滚动';
    else if (ids.includes(null) || new Set(ids).size !== ids.length) page.warning = '无法核实所有行的 ID';
    if (page.warning) return page;
    page.matches = entries.filter(e => view.ids.has(e.id)).map(e => e.row);
    if (!page.matches.length) return page;
    if (view.kind === 'keys') {
      const all = (desktop ? table : cards).querySelectorAll(desktop
        ? 'thead input[type="checkbox"][data-test="select-all"]' : 'input[type="checkbox"][data-test="select-all-mobile"]');
      page.all = all[0]; page.list = desktop ? table : cards;
      if (all.length !== 1 || (page.all.disabled && page.all !== view.disabledAll) || !visible(page.all)
          || page.list.querySelectorAll('[data-test="select-row"]').length !== entries.length) page.warning = '无法确认全选范围';
      for (const entry of entries) {
        const boxes = entry.row.querySelectorAll('input[type="checkbox"][data-test="select-row"]');
        entry.box = boxes[0];
        if (boxes.length !== 1 || entry.box.disabled || (!view.folded.has(entry.row) && !visible(entry.box))) page.warning = '无法确认全选范围';
        else if (view.ids.has(entry.id) && entry.box.checked) page.warning = '测试密钥已选中';
      }
    }
    return page;
  }
  function updateAll(all, entries) {
    all.checked = entries.length > 0 && entries.every(e => e.box.checked);
    all.indeterminate = !all.checked && entries.some(e => e.box.checked);
  }
  function restoreAll(view) {
    if (view.disabledAll) { view.disabledAll.disabled = false; view.disabledAll = null; }
    if (view.selection) {
      const { all, entries, list } = view.selection;
      if (all.isConnected && list.contains(all) && entries.every(e => list.contains(e.box) && resourceRowID(e.row) === e.id)
          && list.querySelectorAll('[data-test="select-row"]').length === entries.length) updateAll(all, entries);
      view.selection = null;
    }
  }
  function drawResources(view, interrupted = false) {
    const page = resourcePage(view);
    if (!page || (!page.matches.length && !page.warning)) return clearResourcePage(view);
    if (view.page !== page.signature || view.bar.parentElement !== page.root) {
      clearResourcePage(view); view.page = page.signature; page.root.prepend(view.bar);
    }
    if (interrupted) {
      view.interrupted = view.expanded = true;
      if (page.all && !page.warning) updateAll(page.all, page.entries);
    }
    if (page.warning) view.expanded = true;
    const folded = new Set(view.expanded ? [] : page.matches);
    for (const node of view.folded) if (!folded.has(node)) node.removeAttribute(FOLDED);
    for (const node of folded) if (!node.hasAttribute(FOLDED)) node.setAttribute(FOLDED, '');
    view.folded = folded;
    if (page.all && folded.size) {
      const shown = page.entries.filter(e => !folded.has(e.row));
      if (!shown.length) { page.all.disabled = true; view.disabledAll = page.all; }
      updateAll(page.all, shown); view.selection = page;
    } else restoreAll(view);
    const label = page.warning ? '测试资源已展开' : `${folded.size ? '显示' : '收起'}测试资源（本页 ${page.matches.length} 条）`;
    const note = page.warning ? `${page.warning}，已展开测试资源，请核对后再操作。`
      : view.interrupted ? '列表已变化，已中止全选并展开测试资源，请核对后再操作。'
      : view.kind !== 'accounts' && folded.size === page.entries.length ? '本页全部为测试资源，可展开查看或翻页。'
      : view.selection ? '全选仅作用于本页可见的业务密钥。' : '';
    view.toggle.disabled = !!page.warning;
    view.toggle.setAttribute('aria-expanded', String(view.expanded));
    if (view.toggle.textContent !== label) view.toggle.textContent = label;
    if (view.note.textContent !== note) view.note.textContent = note;
  }
  // DataTable.vue's @change selects even the folded rows. While folded, drive
  // only its per-row handlers, giving Vue a tick to publish each new selectedKeys.
  async function selectVisibleKeys(event) {
    const view = resources, input = event.target;
    if (view?.kind !== 'keys' || !view.ids.size || !input.matches?.('input[type="checkbox"]') || !input.closest(TABLE)) return;
    scheduleScan();
    const prior = view.selection;
    if (!prior || !prior.root.contains(input) || !input.matches('thead input, [data-test="select-all-mobile"]')) return;
    event.stopImmediatePropagation();
    if (view.selecting) return;
    // Vue may have replaced the header or recycled rows since the last animation frame.
    const page = resourcePage(view);
    if (input !== prior.all || input !== page?.all || page.warning || page.signature !== prior.signature
        || page.entries.some((e, i) => e.box !== prior.entries[i].box)) return drawResources(view, true);
    const checked = input.checked;
    view.selecting = true;
    try {
      for (const { row, id, box } of page.entries) {
        if (view.ids.has(id) || box.checked === checked) continue;
        if (resources !== view || currentKind() !== 'keys' || token() !== state.observedToken) return;
        if (!row.contains(box) || !visible(box) || box.disabled || resourceRowID(row) !== id) return drawResources(view, true);
        box.click();
        await Promise.resolve();
        if (resources !== view) return;
        if (box.checked !== checked) return drawResources(view, true);
      }
    } finally { view.selecting = false; scheduleScan(); }
  }
  // ---- Account schedule marks -------------------------------------------------------------------
  // A window and a fingerprint hold share the Helper summary. The heartbeat
  // reflects enabled upstream plans only, never a test result or schedulability.
  const SYNC_LABELS = ['同步并保存上游分组名称与备注', 'Sync and save upstream group name and notes'];
  const ALARM = 'helper-native-plan-alarm', PRINT = 'helper-native-plan-fingerprint';
  const HEART = 'helper-native-plan-heartbeat';
  const PLAN = 'helper-native-plan', TIP = 'helper-native-plan-tip';
  // items holds the account IDs of one identity on the account list, each with its two markers
  // or with null for "answered: none". failed holds the IDs of a read that did not
  // come back. recheck names accounts saved from their row, to be read again whatever the save
  // answered. ticket numbers the reads: only the newest one may change anything, and a read left
  // behind is abandoned as well.
  const plans = { key: '', items: new Map(), failed: new Set(), recheck: new Set(), ticket: 0, pending: false, asked: null, controller: null };
  const planNames = new WeakMap();
  const tip = { node: null, text: '', pointer: false, focus: false, timer: 0 };
  let tipBox = null;
  function planText(item) {
    // Only what every saved plan was validated with: a value missing here is no summary at all.
    const clock = value => typeof value === 'string' && /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(value);
    const days = item && item.weekdays;
    if (!item || (item.mode !== 'window' && item.mode !== 'rule') || !clock(item.start) || !clock(item.end)
        || typeof item.timezone !== 'string' || !item.timezone.trim() || !Array.isArray(days) || !days.length
        || days.some(n => !Number.isInteger(n) || n < 0 || n > 6)) return null;
    const name = typeof item.name === 'string' ? item.name.trim() : '';
    return `${item.mode === 'rule' ? '共享规则' : '独立计划'}${name ? `：${name}` : ''} · ${formatScheduleWindow(item.start, item.end, item.timezone, days)}`;
  }
  function fingerprintMark(job) {
    if (job?.isolated === true) return { kind: 'isolated', title: '指纹验证已隔离',
      text: job.stop_unconfirmed === false ? '已确认停止新调度。' : '原站停调度待确认，请立即核对调度开关。' };
    if (job?.enabled !== true || job.needs_reselection) return null;
    return { kind: 'fingerprint', title: '定时指纹验证已启用', running: job.running === true,
      text: job.running === true ? '正在验证。' : job.skipped === true ? '最近一轮已跳过，等待下一周期。' : '账号未参与调度时跳过当轮验证。' };
  }
  // The upstream has no batch plan endpoint. Read only on viewport entry,
  // never from the Helper summary or its periodic fingerprint refresh.
  const heart = { rows: new Map(), visible: new Set(), cache: new Map(), starts: [],
    timer: null, pending: null, pauseUntil: 0, menu: null, editor: null };
  const heartObserver = typeof IntersectionObserver === 'function' && new IntersectionObserver(entries => {
    for (const entry of entries) {
      if (entry.isIntersecting && heart.rows.has(entry.target)) heart.visible.add(entry.target);
      else heart.visible.delete(entry.target);
    }
    queueHearts();
  });
  function clearHearts() {
    if (heartObserver) heartObserver.disconnect();
    clearTimeout(heart.timer); heart.timer = null;
    heart.pending?.controller.abort(); heart.pending = null;
    heart.rows.clear(); heart.visible.clear(); heart.cache.clear();
    heart.menu = heart.editor = null;
  }
  function watchHearts(usable) {
    if (!heartObserver) return;
    const rows = new Map(usable.map(([id, info]) => [info.row, id]));
    for (const row of heart.rows.keys()) if (!rows.has(row)) {
      heartObserver.unobserve(row); heart.visible.delete(row);
    }
    let recycled = false;
    for (const [row, id] of rows) if (heart.rows.get(row) !== id) {
      heartObserver.observe(row);
      if (heart.visible.has(row)) recycled = true;
    }
    heart.rows = rows;
    if (recycled) queueHearts();
    // Closing the site's own editor invalidates only the account that opened it.
    if (heart.menu) {
      if (!heart.editor && Date.now() - heart.menu.at >= 60000) { heart.menu = null; return; }
      if (!heart.editor) heart.editor = [...document.querySelectorAll('body > .modal-overlay[role="dialog"] .modal-header > .modal-title')]
        .find(node => /^(定时测试|Scheduled Tests)$/.test(node.textContent.trim()));
      if (heart.editor && !heart.editor.isConnected) {
        const { id } = heart.menu;
        heart.menu = heart.editor = null;
        heart.cache.delete(id);
        if (heart.pending?.id === id) { heart.pending.controller.abort(); heart.pending = null; }
        queueHearts();
      }
    }
  }
  function queueHearts() {
    if (heart.timer || heart.pending || !heart.visible.size || !plans.key || document.hidden || pageHidden) return;
    const now = Date.now();
    if (![...heart.visible].some(row => !(heart.cache.get(heart.rows.get(row))?.until > now))) return;
    heart.starts = heart.starts.filter(at => now - at < 60000);
    const due = Math.max(heart.pauseUntil, (heart.starts.at(-1) || 0) + 500,
      heart.starts.length >= 30 ? heart.starts[0] + 60000 : 0);
    heart.timer = setTimeout(() => {
      heart.timer = null;
      if (Date.now() < due) queueHearts(); else readHeartbeat();
    }, Math.min(2147483647, Math.max(100, due - now)));
  }
  function heartbeatText(data, id) {
    if (!Array.isArray(data) || data.some(p => p?.account_id !== Number(id) || typeof p.enabled !== 'boolean')) return '';
    const active = data.filter(p => p.enabled);
    if (!active.length) return '';
    const models = [...new Set(active.map(p => p.model_id).filter(s => typeof s === 'string' && s.length && s.length <= 150))];
    const names = models.slice(0, 3).join('、') + (models.length > 3 ? '…' : '');
    return `已启用 ${active.length} 个计划` + (names ? ` · ${names}` : '');
  }
  async function readHeartbeat() {
    const identity = state.observedToken;
    const live = () => plans.key && state.phase === 'ready' && !pageHidden && !document.hidden &&
      currentKind() === 'accounts' && identity && identity === token() && identity === state.observedToken;
    if (!live() || heart.pending) return;
    const now = Date.now();
    let id;
    for (const row of heart.visible) {
      const uid = heart.rows.get(row);
      if (uid && !(heart.cache.get(uid)?.until > now) && visible(row) && rowPlanID(row) === uid) { id = uid; break; }
    }
    if (!id) return;
    const controller = new AbortController(), task = { id, controller };
    heart.pending = task; heart.starts.push(now);
    const timer = setTimeout(() => controller.abort(), 8000);
    let text = '';
    try {
      const response = await fetch(`/api/v1/admin/accounts/${id}/scheduled-test-plans`, {
        method: 'GET', credentials: 'omit', mode: 'same-origin', redirect: 'error', cache: 'no-store', signal: controller.signal,
        headers: { Authorization: `Bearer ${identity}`, 'X-Admin-UI-Request': '1' },
      });
      if (heart.pending !== task || !live()) return;
      if (response.ok) {
        // ScheduledTestHandler.ListByAccount returns the array directly, unlike
        // most admin handlers. Also accept the usual successful API envelope.
        const payload = await response.json();
        text = heartbeatText(payload?.code === 0 ? payload.data : payload, id);
      } else if (response.status === 429) {
        const retry = response.headers.get('Retry-After');
        const delay = /^\d+$/.test(retry || '') ? Number(retry) * 1000 : Date.parse(retry) - Date.now();
        heart.pauseUntil = Date.now() + (Number.isFinite(delay) && delay > 0 ? delay : 60000);
      } else if ([401, 403, 404].includes(response.status)) {
        heart.pauseUntil = Date.now() + 60000;
      }
    } catch (_) { /* Missing plans or a failed read must never claim a healthy account. */ }
    finally {
      clearTimeout(timer);
      if (heart.pending === task) {
        heart.pending = null;
        if (live()) {
          heart.cache.delete(id);
          heart.cache.set(id, { text, until: Date.now() + 120000 });
          if (heart.cache.size > 256) heart.cache.delete(heart.cache.keys().next().value);
          scheduleScan(); queueHearts();
        }
      }
    }
  }
  function syncAnchor(row) {
    // The site gives its own button the same words as title and aria-label, in either language.
    // Only that is looked for: no column number, no build attribute, no icon shape.
    const found = [...row.querySelectorAll('button[title][aria-label]')]
      .filter(b => !b.hasAttribute('data-helper-native-action') && SYNC_LABELS.includes(b.title) && b.getAttribute('aria-label') === b.title && visible(b));
    return found.length === 1 ? found[0] : null;
  }
  function accountNameAnchor({ row, mobile }) {
    // OAuth rows have no upstream sync button. Match only the name line of
    // AccountsView's cell-name slot, never the displayed name or email itself.
    let cell;
    if (mobile) {
      const fields = row.querySelectorAll('[data-field="name"]');
      if (fields.length === 1) cell = fields[0].lastElementChild;
    } else cell = columnCell(row, ['名称', 'Name']);
    if (!cell || !visible(cell)) return null;
    const lines = cell.querySelectorAll(':scope > .flex.flex-col > .flex.items-center.gap-1');
    if (lines.length !== 1 || !visible(lines[0]) || lines[0].querySelector('button:not([data-helper-plan])')) return null;
    const name = lines[0].firstElementChild;
    // The optional homepage link is inside a tooltip wrapper. Place the mark
    // beside that wrapper, not inside the link/tooltip's interactive content.
    return name && visible(name) && (name.matches('span.font-medium, a.font-medium') || name.querySelector('a.font-medium')) ? name : null;
  }
  function rowPlanID(node) {
    // The ID the mark's row shows now, corroborated like a guide row should DataTable have fallen back to an index.
    const row = node.closest('tr[data-row-id], [data-helper-native-card]');
    return row ? guideRowID(row, currentRowID(node)) : null;
  }
  function markPlan(node, text, label, fp) {
    // The name says it to assistive technology and the title to a pointer; the note repeats the same
    // text where a keyboard reaches it, and holds the title's place while it is shown.
    const name = `${label} · ${text}`;
    if (planNames.get(node) !== name) {
      if (tip.node === node) tipHide();
      node.dataset.helperPlan = text; planNames.set(node, name);
      if (fp) node.dataset.helperFingerprint = fp.kind;
      else delete node.dataset.helperFingerprint;
      node.setAttribute('title', name); node.setAttribute('aria-label', name);
    }
    node.classList.add(PLAN);
  }
  function unmarkPlan(node) {
    if (!node.classList.contains(PLAN)) return;
    if (tip.node === node) tipHide();
    node.classList.remove(PLAN); delete node.dataset.helperPlan; delete node.dataset.helperFingerprint; planNames.delete(node);
    node.setAttribute('title', actions.accounts[1]); node.setAttribute('aria-label', actions.accounts[1]);
  }
  function openPlan(event) {
    event.preventDefault(); event.stopPropagation();
    if (currentKind() !== 'accounts' || state.phase !== 'ready' || !token() || token() !== state.observedToken) return;
    // As for the 定时 action: a reused row is opened by the ID it shows now.
    const node = event.currentTarget, id = rowPlanID(node);
    if (!id) return;
    if (node.classList.contains(HEART)) {
      if (heart.cache.get(id)?.text === node.dataset.helperPlan) tipShow(node);
      return;
    }
    tipHide();
    accountDialog(id, node.classList.contains(PRINT));
  }
  function reconcilePlans(usable) {
    if (tip.node) tipFollow();
    const stale = new Set(document.querySelectorAll('[data-helper-plan]'));
    for (const [id, info] of usable) {
      const marks = plans.items.get(id), heartbeat = heart.cache.get(id)?.text;
      if (!marks && !heartbeat) continue;
      const { window: text, fp } = marks || {};
      const action = info.group.querySelector('[data-helper-native-action="accounts"]');
      if (action && marks) {
        const detail = [text, fp && `${fp.title} · ${fp.text}`].filter(Boolean).join(' · ');
        markPlan(action, detail, text ? '账号定时设置（已启用）' : '账号定时设置', fp);
        stale.delete(action);
      }
      // Preserve the existing clock placement. Fingerprints also work on
      // OAuth rows, or beside our action if the name column is unavailable.
      const sync = syncAnchor(info.row);
      let anchor = sync || ((fp || heartbeat) && (accountNameAnchor(info) || action));
      if (!anchor) continue;
      function place(css, glyph, detail, label, fingerprint) {
        let node = info.row.querySelector(`.${css}`);
        if (!node) {
          node = element('button', { type: 'button', class: css }, icon(glyph));
          node.addEventListener('click', openPlan);
        } else if (node.dataset.helperFingerprint !== fingerprint?.kind) node.replaceChildren(icon(glyph));
        if (node.previousElementSibling !== anchor) anchor.after(node);
        markPlan(node, detail, label, fingerprint);
        stale.delete(node); anchor = node;
      }
      if (text && sync) place(ALARM, 'alarm', text, '定时已启用');
      if (fp) place(PRINT, fp.kind === 'isolated' ? 'alert' : 'fingerprint', fp.text, fp.title, fp);
      if (heartbeat) place(HEART, 'heartbeat', heartbeat, '原站定时测试已启用');
    }
    // Includes rows that have lost (or changed) their ID since the previous frame.
    for (const node of stale) {
      if (node.hasAttribute('data-helper-native-action')) unmarkPlan(node);
      else { if (tip.node === node) tipHide(); node.remove(); }
    }
  }
  function plansFor(key) {
    // Another identity, another page, or actions not ready: nothing is kept of what was before.
    if (plans.key === key) return;
    clearHearts();
    plans.key = key; plans.items.clear(); plans.failed.clear(); plans.recheck.clear();
    clearTimeout(runningTimer); runningTimer = null;
    plans.ticket++; plans.pending = false; plans.asked = null; plans.controller?.abort(); plans.controller = null; tipHide();
  }
  function recheckPlan(id) {
    // After any answer to a save the row is read again, and the write is never repeated here. Until
    // that read answers the row shows no mark: whether the plan was kept is exactly what it finds out.
    plans.items.delete(id); plans.failed.delete(id); plans.recheck.add(id); scheduleScan();
  }
  // One foreground batch on return from the console, even if the previous read is still out.
  // A scheduled probe can isolate an account while the tab stays open. Keep only
  // visible fingerprint rows fresh; window-only rows need no background reads.
  let runningTimer, refreshDelay;
  function refreshPlans(fingerprintsOnly = false) {
    if (!plans.key || currentKind() !== 'accounts' || document.hidden) return;
    if (fingerprintsOnly) {
      for (const [id, marks] of plans.items) if (marks?.fp) plans.recheck.add(id);
    } else {
      for (const group of [plans.items, plans.failed, plans.asked]) {
        for (const id of group?.keys() || []) plans.recheck.add(id);
      }
    }
    scheduleScan();
  }
  function followRunningPlans() {
    const marks = [...plans.items.values()];
    if (document.hidden || !marks.some(item => item?.fp)) {
      clearTimeout(runningTimer); runningTimer = null;
      return;
    }
    const delay = marks.some(item => item?.fp?.running) ? 15000 : REFRESH_MS;
    if (runningTimer && refreshDelay === delay) return;
    clearTimeout(runningTimer);
    refreshDelay = delay;
    runningTimer = setTimeout(() => { runningTimer = null; refreshPlans(true); }, delay);
  }
  function loadPlans(usable, key) {
    const wanted = new Set(usable.map(([id]) => id));
    // When an account leaves the list, discard both cached and pending data for it.
    for (const group of [plans.items, plans.failed, plans.recheck, plans.asked]) {
      for (const id of group?.keys() || []) if (!wanted.has(id)) group.delete(id);
    }
    followRunningPlans();
    const missing = [...wanted].filter(id => plans.recheck.has(id) || (!plans.items.has(id) && !plans.failed.has(id)));
    if (!missing.length || plans.pending) return; // Coalesce page changes behind the outstanding read.
    const ids = missing.slice(0, 100), credential = token(), ticket = ++plans.ticket, asked = new Set(ids);
    for (const id of ids) { plans.recheck.delete(id); plans.failed.delete(id); }
    plans.pending = true;
    plans.asked = asked;
    plans.controller = new AbortController();
    // An answer counts only while it is still the newest read of the same identity on the same page.
    const live = () => plans.ticket === ticket && state.key === key && currentKind() === 'accounts' && token() === credential;
    request(`/accounts/schedule-summaries?${ids.map(id => `account_id=${id}`).join('&')}`, 'GET', undefined, plans.controller.signal)
      .then(data => {
        if (!live()) return;
        // Answered is answered, with a plan or without: an account the read left out is known to have none.
        for (const id of asked) if (!plans.recheck.has(id)) plans.items.set(id, null);
        for (const item of Array.isArray(data?.items) ? data.items : []) {
          const id = item && String(item.account_id);
          if (!asked.has(id) || plans.recheck.has(id)) continue; // an account saved while this read was out is read again
          const text = planText(item), fp = fingerprintMark(item.fingerprint);
          if (text || fp) plans.items.set(id, { window: text, fp });
        }
      })
      .catch(() => { if (live()) for (const id of asked) if (!plans.recheck.has(id)) { plans.items.delete(id); plans.failed.add(id); } })
      .finally(() => {
        if (plans.ticket === ticket) {
          plans.pending = false; plans.asked = null; plans.controller = null; scheduleScan();
        }
      });
  }
  function tipRestore(node) { const name = planNames.get(node); if (name) node.setAttribute('title', name); }
  function tipShow(node) {
    if (!planNames.get(node)) return;
    clearTimeout(tip.timer);
    if (tip.node !== node) { if (tip.node) tipRestore(tip.node); tip.node = node; node.removeAttribute('title'); }
    const text = node.dataset.helperPlan;
    if (tip.text !== text) {
      tip.text = text;
      if (!tipBox) { tipBox = element('div', { class: TIP, role: 'tooltip' }); document.body.append(tipBox); }
      const fingerprint = node.dataset.helperFingerprint, heartbeat = node.classList.contains(HEART);
      const title = heartbeat ? '原站定时测试已启用' : !fingerprint ? '定时已启用'
        : node.classList.contains(PRINT) ? planNames.get(node).split(' · ')[0] : '账号定时设置';
      const note = heartbeat ? '仅表示计划已启用，不代表测试通过。请在「更多 → 定时测试」查看结果。'
        : !fingerprint ? '有有效的定时计划，不代表此刻正在调度。'
        : fingerprint === 'isolated' ? '停用验证不会解除隔离。' : '启用验证不代表此刻正在调度。';
      tipBox.replaceChildren(element('span', { class: 'helper-native-plan-tip-title' }, title), element('span', {}, text),
        element('span', { class: 'helper-native-plan-tip-note' }, note));
    }
    tipBox.classList.add('is-shown');
    placeTip();
  }
  function tipHide() {
    clearTimeout(tip.timer);
    tip.pointer = false; tip.focus = false; tip.text = '';
    const node = tip.node; tip.node = null;
    if (tipBox) { tipBox.classList.remove('is-shown'); tipBox.replaceChildren(); }
    if (node) tipRestore(node);
  }
  function placeTip() {
    const node = tip.node; if (!node || !tipBox) return;
    const rect = node.getBoundingClientRect(), box = tipBox.getBoundingClientRect();
    const width = document.documentElement.clientWidth, height = document.documentElement.clientHeight, gap = 6, edge = 8;
    if (rect.bottom < 0 || rect.top > height) { tipHide(); return; } // scrolled out of the window with its control
    // Under the control, which leaves the buttons of its own row free; over it near the bottom of the window.
    const top = rect.bottom + gap + box.height > height - edge ? rect.top - gap - box.height : rect.bottom + gap;
    tipBox.style.top = `${Math.round(Math.max(edge, top))}px`;
    tipBox.style.left = `${Math.round(Math.max(edge, Math.min(rect.left, width - box.width - edge)))}px`;
  }
  function tipFollow() { if (tip.node) { if (visible(tip.node)) placeTip(); else tipHide(); } }
  const planControl = target => target instanceof Element ? target.closest('[data-helper-plan]') : null;
  function tipOver(event) {
    const control = planControl(event.target);
    // A pointer has no hover to speak of on a touch screen: a tap opens the same dialog as the 定时 action.
    if (control) { if (event.pointerType !== 'touch') { clearTimeout(tip.timer); tip.pointer = true; tipShow(control); } return; }
    if (tip.node && event.target.closest(`.${TIP}`)) clearTimeout(tip.timer);
  }
  function tipOut(event) {
    if (!tip.node || planControl(event.relatedTarget) || event.relatedTarget?.closest?.(`.${TIP}`)) return;
    // The note stays reachable: the pointer may cross the gap between the control and the note.
    clearTimeout(tip.timer);
    tip.timer = setTimeout(() => { tip.pointer = false; if (!tip.focus) tipHide(); }, 120);
  }
  function tipFocus(event) {
    const control = planControl(event.target);
    if (control && control.matches(':focus-visible')) { tip.focus = true; tipShow(control); }
  }
  function tipBlur(event) {
    if (!planControl(event.target)) return;
    tip.focus = false;
    if (!tip.pointer) tipHide();
  }
  function tipEscape(event) {
    if (event.key !== 'Escape' || !tip.node) return;
    tipHide(); // The note goes; the focus stays where it is
  }
  // ---- User mail highlights ---------------------------------------------------------------------
  // The server decides each row's tint (idle and test reminders are yellow, a mail sent from a template takes
  // the template's colour, the balance rule paints its own) and sends only a tone name; the colours live in
  // native.css. A row with no tone stays plain and only its 邮件 button gets a hover hint.
  const TONES = ['gray', 'yellow', 'green', 'red', 'blue'];
  const TONE = 'helper-native-tone', TONE_BTN = 'helper-native-tone-btn';
  const toneClasses = [TONE, ...TONES.map(name => `${TONE}-${name}`)];
  // refresh names rows to read again while their old answer stays on screen (until its own expiry); fresh
  // names the one row whose read asks the server for a fresh upstream user; visible is the IDs of the list.
  const userMails = { key: '', items: new Map(), failed: new Set(), recheck: new Set(), refresh: new Set(), fresh: new Set(), visible: new Set(), ticket: 0, pending: false, asked: null, controller: null };
  const REFRESH_MS = 60000;
  const life = { timer: 0, away: false };
  const expiry = { timer: 0, at: 0 };
  const balance = { target: null, pending: null };
  function userRowID(row, id) {
    if (!id) return null;
    // Desktop /admin/users renders plain String(id) in the ID column; accept both plain and #id.
    if (!row.matches('tr[data-index]') || row.dataset.index !== id) return id;
    const headers = [...(row.closest('table')?.tHead?.rows[0]?.cells || [])];
    const column = headers.findIndex(h => h.textContent.trim() === 'ID');
    const cell = column >= 0 ? row.cells[column]?.textContent.trim() : '';
    return cell === id || cell === `#${id}` ? id : null;
  }
  function rowUserID(node) {
    const row = node.closest('tr[data-row-id], [data-helper-native-card]');
    return row ? userRowID(row, currentRowID(node)) : null;
  }
  function formatMailTime(value) {
    if (typeof value !== 'string' || !value.trim()) return '';
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return '';
    try {
      const parts = new Intl.DateTimeFormat('zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false }).formatToParts(date);
      const get = type => parts.find(p => p.type === type)?.value || '';
      return `${get('year')}/${get('month')}/${get('day')} ${get('hour')}:${get('minute')}`;
    } catch (_) { return value; }
  }
  function userMailSummary(item) {
    if (!item || typeof item !== 'object') return null;
    let tone = TONES.includes(item.tone) ? item.tone : null;
    const count = Number.isInteger(item.count) && item.count > 0 ? item.count : 0;
    // Mail marks and the balance mark are cleared apart: hasMail is only the mail history, balanceFlag only the balance rule's episode.
    const hasMail = item.has_mail === true || count > 0;
    // A balance colour is shown only until the server's own expiry; no valid expiry means no colour.
    let balanceExpires = 0, balanceFlag = '';
    if (item.source === 'balance' && tone) {
      const until = typeof item.balance_expires_at === 'string' ? Date.parse(item.balance_expires_at) : NaN;
      if (Number.isFinite(until) && until > Date.now()) {
        balanceExpires = until;
        if (typeof item.balance_flag_id === 'string' && item.balance_flag_id && item.balance_flag_id.length <= 200) balanceFlag = item.balance_flag_id;
      } else tone = null;
    }
    if (!tone && !hasMail) return null;
    if (tone) {
      const label = typeof item.tone_label === 'string' && item.tone_label.trim() ? item.tone_label.trim() : '已标记';
      const at = item.source === 'balance' ? '' : formatMailTime(item.tone_at);
      return { tone, hasMail, balanceExpires, balanceFlag, title: `${label}${at ? ` · ${at}` : ''}` };
    }
    const at = formatMailTime(item.at);
    return { tone: null, hasMail, balanceExpires: 0, balanceFlag: '', title: `最近发信${at ? ` · ${at}` : ''}` };
  }
  function reconcileUserMails(usable) {
    const live = new Map(usable);
    const untint = node => { node.classList.remove(...toneClasses); node.removeAttribute('data-helper-tone'); };
    for (const node of document.querySelectorAll(`.${TONE}, [data-helper-tone]`)) {
      const id = rowUserID(node), info = id ? live.get(id) : null, summary = info && info.row === node ? userMails.items.get(id) : null;
      if (!summary?.tone || node.getAttribute('data-helper-tone') !== summary.tone) untint(node);
    }
    for (const btn of document.querySelectorAll(`.${TONE_BTN}, [data-helper-native-action="users"]`)) {
      const id = rowUserID(btn), info = id ? live.get(id) : null, summary = info && info.group === btn.parentElement ? userMails.items.get(id) : null;
      if (!summary) {
        btn.classList.remove(TONE_BTN);
        if (btn.getAttribute('title') !== actions.users[1]) btn.setAttribute('title', actions.users[1]);
        if (btn.getAttribute('aria-label') !== actions.users[1]) btn.setAttribute('aria-label', actions.users[1]);
      } else if (summary.tone) {
        btn.classList.add(TONE_BTN);
        // The aria-label overrides the visible text, so it must keep the action name
        // (same pattern as markPlan) or screen readers lose what the button does.
        const accessible = `${actions.users[1]} · ${summary.title}`;
        if (btn.getAttribute('title') !== summary.title) btn.setAttribute('title', summary.title);
        if (btn.getAttribute('aria-label') !== accessible) btn.setAttribute('aria-label', accessible);
      } else {
        btn.classList.remove(TONE_BTN);
        if (btn.getAttribute('title') !== summary.title) btn.setAttribute('title', summary.title);
        if (btn.getAttribute('aria-label') !== actions.users[1]) btn.setAttribute('aria-label', actions.users[1]);
      }
    }
    for (const [id, info] of live) {
      const summary = userMails.items.get(id);
      if (!summary?.tone) continue;
      if (info.row.getAttribute('data-helper-tone') === summary.tone && info.row.classList.contains(TONE)) continue;
      info.row.classList.remove(...toneClasses);
      info.row.classList.add(TONE, `${TONE}-${summary.tone}`);
      info.row.setAttribute('data-helper-tone', summary.tone);
    }
  }
  function userMailsFor(key) {
    if (userMails.key === key) return;
    userMails.key = key; userMails.items.clear(); userMails.failed.clear(); userMails.recheck.clear();
    userMails.refresh.clear(); userMails.fresh.clear(); userMails.visible = new Set(); balance.pending = null;
    balance.target = null; lifecycle(false); armExpiry();
    userMails.ticket++; userMails.pending = false; userMails.asked = null; userMails.controller?.abort(); userMails.controller = null;
  }
  function recheckUserMail(id) {
    userMails.items.delete(id); userMails.failed.delete(id); userMails.recheck.add(id); scheduleScan();
  }
  // A read whose answer is trusted over what is shown: the one row asks the server for a fresh upstream user, and
  // keeps its old state on screen until that answers (an old colour still ends at its own expiry).
  function refreshUserMail(id) { userMails.refresh.add(id); userMails.fresh.add(id); scheduleScan(); }
  function refreshUsers() {
    // Everything listed is marked for one newer batch read. A read already out does not serve as
    // that read: its snapshot predates this moment, so the marks must survive until it settles and
    // the next read goes out — dropping them here would keep a recovered balance coloured for
    // another whole minute after a foreground return or the minute timer.
    if (currentKind() !== 'users' || state.phase !== 'ready') return;
    for (const id of userMails.visible) userMails.refresh.add(id);
    scheduleScan();
  }
  function expireBalances() {
    const now = Date.now();
    for (const [id, summary] of userMails.items) {
      if (summary?.balanceExpires && summary.balanceExpires <= now) { userMails.items.delete(id); userMails.failed.delete(id); userMails.recheck.add(id); }
    }
  }
  function armExpiry() {
    let next = 0;
    for (const summary of userMails.items.values()) if (summary?.balanceExpires && (!next || summary.balanceExpires < next)) next = summary.balanceExpires;
    if (next === expiry.at) return;
    clearTimeout(expiry.timer); expiry.timer = 0; expiry.at = next;
    if (next) expiry.timer = setTimeout(() => { expiry.timer = 0; expiry.at = 0; scheduleScan(); }, Math.min(Math.max(next - Date.now(), 0) + 50, 2147483000));
  }
  function lifecycle(on) {
    // About once a minute while the user list is on screen and the page is shown; nothing otherwise.
    if (on && !life.timer) life.timer = setInterval(() => { if (!document.hidden) refreshUsers(); }, REFRESH_MS);
    else if (!on && life.timer) { clearInterval(life.timer); life.timer = 0; }
  }
  function flushBalance() {
    // The official #balance-form was submitted. Once it is gone (or after 30 seconds) the row it was for is read once, freshly.
    const pending = balance.pending; if (!pending) return;
    // The form being open past thirty seconds is the deadline, not a reason to forget the watch:
    // the row is read once even then, because a save that slow may still have committed.
    if (pending.form.isConnected && Date.now() - pending.at <= 30000) return;
    balance.pending = null;
    if (pending.id && userMails.visible.has(pending.id)) refreshUserMail(pending.id); else refreshUsers();
  }
  function loadUserMails(usable, key) {
    const wanted = new Set(usable.map(([id]) => id));
    userMails.visible = wanted;
    for (const group of [userMails.items, userMails.failed, userMails.recheck, userMails.refresh, userMails.fresh, userMails.asked]) {
      for (const id of group?.keys() || []) if (!wanted.has(id)) group.delete(id);
    }
    const missing = [...wanted].filter(id => userMails.recheck.has(id) || userMails.refresh.has(id) || (!userMails.items.has(id) && !userMails.failed.has(id)));
    if (!missing.length || userMails.pending) return;
    const target = missing.find(id => userMails.fresh.has(id));
    const ids = target ? [target] : missing.slice(0, 100), credential = token(), ticket = ++userMails.ticket, asked = new Set(ids);
    for (const id of ids) { userMails.recheck.delete(id); userMails.refresh.delete(id); userMails.fresh.delete(id); }
    userMails.pending = true;
    userMails.asked = asked;
    userMails.controller = new AbortController();
    const live = () => userMails.ticket === ticket && state.key === key && currentKind() === 'users' && token() === credential;
    // A row asked for again while this read was out is left to that newer read: its answer is a
    // snapshot from before the refresh was marked, so it must never overwrite what is shown.
    const superseded = id => userMails.recheck.has(id) || userMails.refresh.has(id) || userMails.fresh.has(id);
    request(`/users/mail-summaries?${ids.map(id => `user_id=${id}`).join('&')}${target ? '&refresh=true' : ''}`, 'GET', undefined, userMails.controller.signal)
      .then(data => {
        if (!live()) return;
        for (const id of asked) if (!superseded(id)) { userMails.items.set(id, null); userMails.failed.delete(id); }
        for (const item of Array.isArray(data?.items) ? data.items : []) {
          const id = item && String(item.user_id);
          if (!asked.has(id) || superseded(id)) continue;
          const summary = userMailSummary(item);
          if (summary) userMails.items.set(id, summary);
        }
      })
      // A failed read changes nothing shown: an old colour still ends at its own expiry, never later.
      .catch(() => { if (live()) for (const id of asked) if (!superseded(id) && !userMails.items.has(id)) userMails.failed.add(id); })
      .finally(() => {
        if (userMails.ticket === ticket) {
          userMails.pending = false; userMails.asked = null; userMails.controller = null; scheduleScan();
        }
      });
  }
  // ---- 清除提醒标记 inside the official row 更多 menu ----------------------------------------------
  // The menu is teleported to <body>, so a click on a row's 更多 button is remembered and the menu that
  // opens next is matched by structure (a py-1 list that ends with the red 删除 item). No match, nothing added.
  const MENU_ITEM = 'flex w-full items-center gap-2 px-4 py-2 text-sm text-gray-700 hover:bg-gray-100 dark:text-gray-300 dark:hover:bg-dark-700';
  const moreMenu = { id: null, at: 0 };
  function observeMoreMenu(event) {
    const control = event.target instanceof Element ? event.target.closest('button') : null;
    if (tip.node?.classList.contains(HEART) && control !== tip.node) tipHide();
    if (!control || control.hasAttribute('data-helper-native-action')) return;
    if (currentKind() === 'accounts' && plans.key) {
      if (!heart.editor && /^(更多|More)$/.test(control.textContent.trim())) {
        const id = rowPlanID(control);
        heart.menu = id ? { id, at: Date.now() } : null;
      }
      return;
    }
    if (currentKind() !== 'users') return;
    const label = control.textContent.trim();
    if (/^(更多|More)$/.test(label)) {
      const id = rowUserID(control);
      if (id) { moreMenu.id = id; moreMenu.at = Date.now(); }
    } else if (/^(充值|退款|Deposit|Withdraw|Refund)$/.test(label)) {
      // Which user the official balance form is for: the row of the button, or of the menu it was chosen from.
      const id = rowUserID(control) || (moreMenu.id && Date.now() - moreMenu.at <= 60000 ? moreMenu.id : null);
      balance.target = { id, at: Date.now() };
    }
  }
  function observeBalanceForm(event) {
    // Only that the official form was sent: nothing in it is read, and nothing is intercepted.
    const form = event.target;
    if (!(form instanceof HTMLFormElement) || form.id !== 'balance-form' || currentKind() !== 'users' || state.phase !== 'ready') return;
    const target = balance.target && Date.now() - balance.target.at < 1800000 ? balance.target.id : null;
    balance.pending = { id: target, form, at: Date.now() };
  }
  const MENU_ENTRIES = {
    'clear-marks': ['清除提醒标记', '清除此用户的邮件标记，行恢复正常显示；发信记录保留'],
    'clear-balance': ['清除余额标记', '清除这次余额标记，行恢复原样；不改余额，条件解除后再次跌破或新的一天会重新标记'],
  };
  function menuEntry(kind, id, flag) {
    const [label, title] = MENU_ENTRIES[kind];
    const item = element('button', { type: 'button', class: MENU_ITEM, 'data-helper-native-menu': kind, 'data-helper-user': id, ...(flag ? { 'data-helper-flag': flag } : {}), title }, icon('x'), label);
    item.addEventListener('click', async event => {
      event.preventDefault(); event.stopPropagation();
      if (item.disabled || currentKind() !== 'users' || !token() || token() !== state.observedToken) return;
      const key = state.key;
      // The balance mark is cleared by the episode it was drawn for: a mark that has moved on is read again, not cleared.
      if (kind === 'clear-balance' && userMails.items.get(id)?.balanceFlag !== flag) { item.remove(); refreshUserMail(id); return; }
      item.disabled = true; item.textContent = '正在清除…';
      try {
        if (kind === 'clear-balance') await request(`/users/${id}/balance-flag/dismiss`, 'POST', { balance_flag_id: flag });
        else await request(`/users/${id}/mail-marks/clear`, 'POST', {});
        if (state.key === key) recheckUserMail(id);
        item.remove();
        document.body.click(); // The official menu closes on an outside click.
      } catch (error) {
        item.disabled = false; item.textContent = label; item.title = errorMessage(error); item.classList.add('text-red-600');
        if (kind === 'clear-balance' && state.key === key) refreshUserMail(id); // maybe stale: the row shows what the server says now
      }
    });
    return item;
  }
  function scanMoreMenu() {
    const ready = currentKind() === 'users' && state.phase === 'ready';
    for (const list of document.querySelectorAll('body div.py-1')) {
      if (list.closest(TABLE)) continue;
      // Entries drawn follow the row's marks as they are now: one the marks no longer back goes.
      for (const node of list.querySelectorAll(':scope > [data-helper-native-menu]')) {
        const summary = userMails.items.get(node.dataset.helperUser || '');
        const backed = ready && node.dataset.helperUser === moreMenu.id && summary
          && (node.dataset.helperNativeMenu === 'clear-balance' ? summary.balanceFlag && summary.balanceFlag === node.dataset.helperFlag : summary.hasMail);
        if (!backed && !node.disabled) node.remove();
      }
      const items = [...list.querySelectorAll(':scope > button:not([data-helper-native-menu])')], remove = items[items.length - 1];
      if (!ready || items.length < 3 || !remove || !/text-red-/.test(remove.className) || !moreMenu.id || Date.now() - moreMenu.at > 60000) continue;
      const id = moreMenu.id, summary = userMails.items.get(id);
      const have = new Set([...list.querySelectorAll(':scope > [data-helper-native-menu]')].map(node => node.dataset.helperNativeMenu));
      const divider = remove.previousElementSibling, before = divider && divider.tagName === 'DIV' ? divider : remove;
      // Nothing to clear: a plain row gets the plain menu. The two clears are separate entries.
      let added = false;
      if (summary?.hasMail && !have.has('clear-marks')) { list.insertBefore(menuEntry('clear-marks', id, ''), before); added = true; }
      if (summary?.balanceFlag && !have.has('clear-balance')) { list.insertBefore(menuEntry('clear-balance', id, summary.balanceFlag), before); added = true; }
      // The entries make the menu taller than upstream's fixed 240px positioning estimate, so near the
      // viewport bottom the added entries (or even 删除) would be clipped. Once the list changes, slide
      // the whole menu up into view: a menu that already fits is never moved, upstream positioning included.
      if (added) {
        const menu = list.parentElement;
        if (menu) {
          const rect = menu.getBoundingClientRect();
          const bottom = rect.bottom, height = window.innerHeight;
          if (bottom > height - 4) menu.style.top = `${Math.round(Math.max(4, rect.top - (bottom - (height - 4))))}px`;
        }
      }
    }
  }
  // ---- A group's guide inside the official Use Key dialog ---------------------------------------
  // state.useKey follows one click on the official Use Key button:
  //   { id, credential, button, seen, at }                      the click, waiting for the dialog Vue opens
  //   + { overlay, root, tabs, nav, description }               that dialog, matched by structure, guide being read
  //   + { guide }                                               the guide folded into it
  // The only text read in the dialog is its own title: never the key, never the code blocks.
  const USE_KEY_TITLES = new Set(['使用 API 密钥', 'Use API Key']);
  // <Transition name="modal"> of BaseDialog.vue while the overlay is on its way out.
  const leaving = overlay => /(^|\s)modal-leave-(active|from|to)(\s|$)/.test(overlay.className);
  function useKeyTarget(control, known) {
    // The official Use Key button and the numeric ID of the key in its row, read when it is asked for.
    if (!control.isConnected || !control.closest(TABLE)) return null;
    const group = control.parentElement, info = (known || rows()).find(item => item.group === group);
    const id = info ? guideRowID(info.row, info.id) : null;
    return id && guideAnchor(group, 'keys') === control ? { id } : null;
  }
  function useKeyModal(overlay) {
    // BaseDialog.vue shell and UseKeyModal.vue tutorial: the description first, then the client tabs.
    if (!overlay.matches(USE_KEY_MODAL)) return null;
    const panel = overlay.firstElementChild, header = panel?.firstElementChild, body = header?.nextElementSibling;
    const footer = body?.nextElementSibling, root = body?.firstElementChild, title = header?.firstElementChild;
    // What may follow the panel is helper-owned: this guide's zoom layer, or the textarea of
    // a copy fallback that must live inside the modal. Anything else the dialog gains is not
    // the shell this was matched on.
    if (!panel?.matches('div.modal-content') || panel !== overlay.firstElementChild) return null;
    for (const extra of overlay.children) {
      if (extra !== panel && !extra.matches('.gh-step-zoom, textarea.helper-guide-copy-source')) return null;
    }
    // BaseDialog labels the dialog with the id of its own title, which names this dialog in either language.
    if (!header?.matches('div.modal-header') || !title?.matches('h3.modal-title') || !title.id || overlay.getAttribute('aria-labelledby') !== title.id) return null;
    if (!USE_KEY_TITLES.has(title.textContent.trim())) return null;
    if (!body?.matches('div.modal-body') || body.children.length !== 1 || (footer && !footer.matches('div.modal-footer'))) return null;
    if (!root?.matches('div') || !root.firstElementChild?.matches('p')) return null;
    const nav = root.querySelector(':scope > div > nav[aria-label="Client"]');
    if (!nav || nav.parentElement.children.length !== 1 || !root.querySelector('pre')) return null;
    return { root, description: root.firstElementChild, tabs: nav.parentElement, nav };
  }
  function observeUseKey(event) {
    // Capture only. The official handler still opens its own dialog; this notes which key it is for.
    if (currentKind() !== 'keys') return;
    const control = event.target.closest?.('button');
    if (!control || control.disabled || control.hasAttribute('data-helper-native-action')) return;
    const target = useKeyTarget(control), credential = token();
    if (!target || !credential) return;
    clearUseKey();
    state.useKey = { id: target.id, credential, button: control, seen: new Set(document.querySelectorAll(OVERLAYS)), at: performance.now() };
    setTimeout(scanUseKey, 0);
  }
  function settled(use) {
    // An answer belongs to a dialog only while everything the request was based on is still what it was.
    const live = state.useKey === use && currentKind() === 'keys' && token() === use.credential && use.overlay.isConnected && !leaving(use.overlay);
    const modal = live ? useKeyModal(use.overlay) : null;
    if (!(modal && modal.root === use.root && modal.tabs === use.tabs && modal.nav === use.nav && useKeyTarget(use.button)?.id === use.id)) {
      if (state.useKey === use) clearUseKey(); // Drop any attached host as well as the in-flight read.
      return false;
    }
    return true;
  }
  function scanUseKey(known) {
    const use = state.useKey;
    if (!use) return;
    if (currentKind() !== 'keys' || token() !== use.credential) { clearUseKey(); return; }
    // A shown guide stays only while the dialog is still open and its row still is the key that was clicked:
    // a row reused for another key takes the guide back, and asks for nothing on its own.
    if (use.guide) { if (use.overlay.isConnected && useKeyTarget(use.button, known)?.id === use.id) applyGuide(use.guide); else clearUseKey(); return; }
    if (use.overlay) { if (!use.overlay.isConnected) state.useKey = null; return; }
    if (performance.now() - use.at > OPEN_WINDOW) { state.useKey = null; return; }
    // Only a dialog that appeared after the click, one of them, still opening, and only the official tutorial.
    const fresh = [...document.body.children].filter(node => node.nodeType === 1 && node.matches(OVERLAYS) && !use.seen.has(node));
    const opened = fresh.filter(node => !leaving(node));
    if (opened.length !== 1) { if (fresh.length) state.useKey = null; return; }
    const modal = useKeyModal(opened[0]);
    if (!modal) { state.useKey = null; return; }
    Object.assign(use, modal, { overlay: opened[0] });
    const answer = {};
    request(`/native/keys/${use.id}/key-guide`, 'GET', undefined, undefined, answer)
      .then(data => { if (settled(use)) foldGuide(use, data, answer.headers || null); })
      .catch(() => { if (state.useKey === use) state.useKey = null; });
  }
  function hasMatter(node) {
    // Text of its own, or an element with text in it: a guide always names something. A comment is nothing.
    return node.nodeType === 3 ? node.data.trim() !== '' : (node.nodeType === 1 || node.nodeType === 11) && node.textContent.trim() !== '';
  }
  function guideLabel() { return /^en/i.test(document.documentElement.lang) ? 'Guide' : '接入指南'; }
  function setDisplay(node, off, prior) {
    // `hidden` keeps Tailwind's spacing right; official nodes keep display classes, so it is not enough alone.
    if (off) {
      if (!prior.has(node)) prior.set(node, [node.style.getPropertyValue('display'), node.style.getPropertyPriority('display')]);
      node.setAttribute('hidden', ''); node.style.setProperty('display', 'none', 'important');
    } else {
      const saved = prior.get(node) || [];
      node.removeAttribute('hidden'); node.style.removeProperty('display');
      if (saved[0]) node.style.setProperty('display', saved[0], saved[1]);
      prior.delete(node);
    }
  }
  function showable(doc) {
    // A client shows only with a system of its own and a block with something in it — code with
    // content, or a picture step with any of its parts — the least the server accepts.
    const filled = block => block && (block.kind === 'step'
      ? [block.title, block.text, block.image, block.caption].some(value => typeof value === 'string' && value.trim())
      : typeof block.content === 'string' && block.content.trim());
    const system = value => value && Array.isArray(value.blocks) && value.blocks.some(filled);
    return Array.isArray(doc.clients) && doc.clients.some(client => client && typeof client.name === 'string' && Array.isArray(client.systems) && client.systems.some(system));
  }
  // A picture step's reference: the bundled example or an uploaded ID the member may read back
  // for the key this very dialog is about. Loads outlive nothing: what they answer is a data URL
  // painted inside this dialog's own copy of the guide.
  function memberImageIO(keyID) {
    return { load: guideImageSrc(`/native/keys/${keyID}/key-guide`) };
  }
  // The member's own key, fetched from the site's own key detail endpoint with her own session.
  // Nothing of it is logged, stored or sent anywhere: it lives in this dialog's closure, and the
  // dialog's teardown aborts the read. Answers are classified, never trusted: 'ready' carries the
  // verified plaintext; 'failed' leaves the written placeholders in place; 'withdraw' means the
  // situation the guide was read for no longer holds, and the whole guide goes back.
  async function readOwnKey(use, guide) {
    const controller = new AbortController();
    guide.keyAbort = controller;
    const timer = setTimeout(() => controller.abort(), 10000);
    try {
      const response = await fetch(`/api/v1/keys/${use.id}`, { method: 'GET', credentials: 'omit', redirect: 'error', cache: 'no-store', signal: controller.signal,
        headers: { Authorization: `Bearer ${use.credential}`, Accept: 'application/json' } });
      if (!response.ok) return { outcome: response.status === 401 || response.status === 403 || response.status === 404 ? 'withdraw' : 'failed' };
      let body;
      try { body = await response.json(); } catch (_) { return { outcome: 'failed' }; }
      // An answer whose shape cannot be confirmed is context the guide must not stand on.
      if (!body || body.code !== 0 || !body.data || typeof body.data !== 'object') return { outcome: 'withdraw' };
      const data = body.data;
      const keyValue = typeof data.key === 'string' ? data.key : '';
      const same = (a, b) => Number.isSafeInteger(a) && a > 0 && String(a) === b;
      // The key this dialog was read for must still be this member's own key in this group:
      // anything else is a changed situation the guide must not stand on.
      if (!same(data.id, use.id) || !same(data.user_id, use.guideUserId) || !same(data.group_id, use.guideGroupId)) return { outcome: 'withdraw' };
      // Upstream accepts custom keys without an sk- prefix. Never interpolate a mask, whitespace
      // or shell/JSON metacharacters into a copyable command; fall back to manual entry instead.
      if (!/^[a-zA-Z0-9_-]{16,512}$/.test(keyValue)) return { outcome: 'failed' };
      return { outcome: 'ready', key: keyValue };
    } catch (error) {
      // A teardown abort is a cancellation; only a genuinely unanswered read degrades to placeholders.
      return { outcome: state.useKey === use && use.guide === guide ? 'failed' : 'cancelled' };
    } finally {
      clearTimeout(timer);
      if (guide.keyAbort === controller) guide.keyAbort = null;
    }
  }
  function foldGuide(use, data, headers) {
    // {text} alone is the first version's notes, shown inline. With clients the group also chose
    // how they meet the official tutorial: added to its client tabs, or in place of it.
    const doc = data && typeof data === 'object' ? data : {}, notes = typeof doc.text === 'string' ? doc.text : '';
    const shown = showable(doc);
    if (!shown && !notes.trim()) return; // No guide for this group: the official tutorial stays as it is.
    // Notes alone, or beside clients that cannot show anything, stay inline: the tutorial's place is taken only by a guide that can be shown.
    const kind = shown ? (doc.mode === 'replace' ? 'replace' : 'tab') : 'note';
    const render = window.helperKeyGuideUI?.render;
    // What the server vouched for when it answered this key's guide: filling in the key is only
    // ever measured against these IDs, never against anything read from the page.
    use.guideUserId = headers && validID(headers.get('X-Guide-User-Id') || '');
    use.guideGroupId = headers && validID(headers.get('X-Guide-Group-Id') || '');
    // Read only for the system being shown, never while the appended tab is hidden. The
    // promise and plaintext belong to this activation, not to a key ID shared across dialogs.
    const paint = guide => {
      const generation = ++guide.generation;
      const current = () => guide.generation === generation && use.guide === guide && settled(use);
      let pending;
      const readKey = () => pending ??= Promise.resolve().then(async () => {
        if (!current()) return null;
        const answer = await readOwnKey(use, guide);
        if (!current() || answer.outcome === 'cancelled') return null;
        if (answer.outcome === 'withdraw') { clearUseKey(); return null; }
        return answer.outcome === 'ready' ? answer.key : '';
      });
      let content;
      try {
        content = render(doc, { client: guide.client, system: guide.system,
          onSelect: (client, system) => { guide.client = client; guide.system = system; },
          readKey: use.guideUserId && use.guideGroupId ? readKey : null,
          io: { ...memberImageIO(use.id), current } });
      } catch (_) { return false; }
      if (!(content instanceof Node) || !hasMatter(content)) return false;
      guide.host.replaceChildren(content);
      return true;
    };
    // Pre-flight before anything is installed: a guide that renders to nothing never folds in.
    if (kind === 'note') {
      let content = null;
      if (typeof render === 'function') {
        try { content = render(doc, {}); } catch (_) { content = null; }
      }
      if (!(content instanceof Node) || !hasMatter(content)) content = element('pre', { class: 'helper-native-guide' }, notes);
      if (!hasMatter(content)) return;
      const guide = { kind, active: false, idle: false, demoted: [], prior: new Map(), host: null, tab: null, note: element('div', { 'data-helper-guide-note': 'true' }, content), generation: 0 };
      use.guide = guide;
      use.overlay.setAttribute('data-helper-guide', kind); use.overlay.setAttribute('data-helper-guide-key', use.id);
      applyGuide(guide);
      return;
    }
    const guide = { kind, active: false, idle: false, demoted: [], prior: new Map(), host: element('div', { 'data-helper-guide-content': kind, role: 'region', 'aria-label': guideLabel() }), tab: null, note: null, generation: 0, keyAbort: null };
    if (typeof render !== 'function' || (kind === 'replace' && !paint(guide))) return;
    if (kind === 'tab') {
      guide.tab = element('button', { type: 'button', class: `${TAB_CLASS} ${TAB_OFF}`, 'data-helper-guide-tab': 'true', 'aria-pressed': 'false' },
        element('span', { class: 'flex items-center gap-2' }, icon('book'), guideLabel()));
      guide.tab.addEventListener('click', event => {
        event.preventDefault(); event.stopPropagation();
        if (!guide.active && use.guide === guide && settled(use)) {
          if (!paint(guide)) { clearUseKey(); return; }
          guide.active = true; applyGuide(guide);
        }
      });
      // Leaving for an official tab hands the tutorial back before Vue switches that tab.
      guide.leave = event => {
        const native = event.target.closest?.('button');
        if (state.useKey === use && guide.active && native && native !== guide.tab && native.parentElement === use.nav) {
          guide.active = false; guide.generation++; guide.keyAbort?.abort();
          guide.host.replaceChildren(); applyGuide(guide);
        }
      };
      use.nav.addEventListener('click', guide.leave, true);
    }
    use.guide = guide;
    use.overlay.setAttribute('data-helper-guide', kind); use.overlay.setAttribute('data-helper-guide-key', use.id);
    applyGuide(guide);
  }
  function applyGuide(guide) {
    const use = state.useKey;
    if (!use || use.guide !== guide) return;
    const modal = useKeyModal(use.overlay);
    if (!modal || modal.root !== use.root || modal.tabs !== use.tabs || modal.nav !== use.nav) { clearUseKey(); return; }
    // Vue may render parts of the tutorial again; the fold follows, and touches only what changed.
    const off = guide.kind === 'replace' || guide.active;
    if (guide.note && !guide.note.isConnected) use.description.after(guide.note);
    if (guide.host) {
      if (!guide.host.isConnected) use.tabs.after(guide.host);
      const idle = guide.kind === 'tab' && !guide.active;
      if (idle !== guide.idle) { guide.idle = idle; setDisplay(guide.host, idle, guide.prior); }
    }
    if (guide.tab) {
      // Last of the official tabs, as on a desktop; the strip scrolls on narrow screens, so there
      // the guide comes first and is seen without scrolling.
      const first = NARROW.matches, placed = first ? use.nav.firstElementChild === guide.tab : guide.tab.nextElementSibling === null;
      if (guide.tab.parentElement !== use.nav || !placed) use.nav.insertBefore(guide.tab, first ? use.nav.firstElementChild : null);
      if ((guide.tab.getAttribute('aria-pressed') === 'true') !== guide.active) {
        guide.tab.setAttribute('aria-pressed', String(guide.active)); guide.tab.className = `${TAB_CLASS} ${guide.active ? TAB_ON : TAB_OFF}`;
      }
      for (const entry of guide.demoted) if (!guide.active && entry.button.className === entry.off) entry.button.className = entry.on;
      if (guide.active) for (const native of use.nav.children) {
        if (native === guide.tab || guide.demoted.some(entry => entry.button === native) || !native.classList.contains('border-primary-500')) continue;
        const on = native.className, demoted = on.replace(TAB_ON, TAB_OFF);
        if (demoted !== on) { guide.demoted.push({ button: native, on, off: demoted }); native.className = demoted; }
      }
      if (!guide.active) guide.demoted = [];
    }
    for (const node of use.root.children) {
      if (node === guide.host || node === guide.note || (guide.kind === 'tab' && node === use.tabs)) continue;
      if (node.hasAttribute(OFF) !== off) { setDisplay(node, off, guide.prior); if (off) node.setAttribute(OFF, 'true'); else node.removeAttribute(OFF); }
    }
  }
  function clearUseKey() {
    // Forgets the click and puts the official tutorial back the way it was. Everything the
    // guide held — the read of the member's key above all — is cancelled and dropped with it.
    const use = state.useKey; state.useKey = null;
    const guide = use?.guide;
    if (!guide) return;
    if (guide.keyAbort) { guide.keyAbort.abort(); guide.keyAbort = null; }
    guide.generation++;
    guide.host?.replaceChildren();
    use.nav.removeEventListener('click', guide.leave, true);
    for (const node of use.root.querySelectorAll(`:scope > [${OFF}]`)) { node.removeAttribute(OFF); setDisplay(node, false, guide.prior); }
    for (const entry of guide.demoted) if (entry.button.className === entry.off) entry.button.className = entry.on;
    guide.tab?.remove(); guide.host?.remove(); guide.note?.remove();
    use.overlay.removeAttribute('data-helper-guide'); use.overlay.removeAttribute('data-helper-guide-key');
  }
  function scan() {
    state.scheduled = false;
    const kind = currentKind(), credential = checkIdentity(), key = `${kind || ''}:${credential}`;
    if (kind === 'redeem') scanRedeem(); else clearRedeem();
    scanResources(kind, credential);
    const availableRows = kind && kind !== 'redeem' ? rows() : [];
    const groups = new Set(availableRows.map(info => info.group));
    for (const node of document.querySelectorAll('[data-helper-native-action]')) {
      if (!kind || !groups.has(node.parentElement) || node.dataset.helperNativeAction !== kind || state.phase !== 'ready') node.remove();
    }
    scanUseKey(availableRows);
    scanCampaigns();
    scanClaims();
    scanPolls();
    if (lastCheckStart >= 0) updateCheckHint();
    if (!kind || kind === 'redeem') {
      plansFor(''); reconcilePlans([]);
      userMailsFor(''); reconcileUserMails([]);
      state.key = ''; state.phase = 'idle'; document.querySelector('[data-helper-native-unavailable]')?.remove(); updateMobileHint(null, []); return;
    }
    if (state.key !== key) {
      state.key = key; state.phase = credential ? 'loading' : 'error'; state.error = '请先登录 sub2api。';
      // Guide routes authorize the clicked row themselves; they need no administrator status.
      if (kind === 'keys' || kind === 'groups') state.phase = credential ? 'ready' : 'idle';
      // The account list needs only the default timezone; mail readiness is the users page's cost.
      else if (credential) request(kind === 'accounts' ? '/status?include_mail=false' : '/status').then(data => { if (state.key === key) { state.status = data; state.phase = 'ready'; scheduleScan(); } }).catch(error => { if (state.key === key) { state.phase = 'error'; state.error = errorMessage(error); scheduleScan(); } });
    }
    const indicator = document.querySelector('[data-helper-native-unavailable]');
    if (state.phase === 'ready') { indicator?.remove(); for (const info of availableRows) inject(info, kind); }
    else if (state.phase === 'error' && availableRows.length) {
      if (indicator) { indicator.disabled = false; indicator.title = state.error; }
      if (indicator && indicator.parentElement !== availableRows[0].group) indicator.remove();
      if (!document.querySelector('[data-helper-native-unavailable]')) availableRows[0].group.append(element('button', { type: 'button', class: 'helper-native-unavailable', 'data-helper-native-unavailable': 'true', title: state.error, 'aria-label': '重试连接助手', onclick: event => { event.preventDefault(); event.stopPropagation(); event.currentTarget.disabled = true; state.key = ''; state.phase = 'idle'; scheduleScan(); } }, '助手暂不可用 · 重试'));
    }
    updateMobileHint(kind, availableRows);
    // The marks are as ready as the actions, and only on the account list.
    const ready = kind === 'accounts' && state.phase === 'ready';
    syncFingerprintLink();
    if (ready) openFingerprintLink();
    plansFor(ready ? key : '');
    const usable = ready ? availableRows.map(info => [guideRowID(info.row, info.id), info]).filter(([id]) => id) : [];
    if (ready) watchHearts(usable);
    reconcilePlans(usable);
    if (ready) loadPlans(usable, key);
    // Reminded-user row highlights follow the same lifecycle on /admin/users.
    const usersReady = kind === 'users' && state.phase === 'ready';
    userMailsFor(usersReady ? key : '');
    if (usersReady) expireBalances();
    const usableUsers = usersReady ? availableRows.map(info => [userRowID(info.row, info.id), info]).filter(([id]) => id) : [];
    reconcileUserMails(usableUsers);
    if (usersReady && !document.hidden) {
      userMails.visible = new Set(usableUsers.map(([id]) => id));
      flushBalance(); loadUserMails(usableUsers, key);
    }
    armExpiry(); lifecycle(usersReady && !document.hidden);
    scanMoreMenu();
  }
  function scheduleScan() { if (!state.scheduled) { state.scheduled = true; requestAnimationFrame(scan); } }
  observeUpdateChecks();
  const observer = new MutationObserver(scheduleScan);
  observer.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['data-row-id', 'hidden', 'aria-hidden'] });
  document.addEventListener('change', selectVisibleKeys, true);
  document.addEventListener('click', observeUseKey, true);
  document.addEventListener('click', observeMoreMenu, true);
  // The note on an account plan mark: shown to a pointer that rests on it and to a keyboard that focuses it.
  for (const [name, handler] of [['pointerover', tipOver], ['pointerout', tipOut], ['focusin', tipFocus], ['focusout', tipBlur], ['keydown', tipEscape]]) document.addEventListener(name, handler);
  document.addEventListener('scroll', tipFollow, true);
  function onNavigation() {
    // Vue can replace history state on initial mount, and a fragment change may fire both
    // popstate and hashchange. Do not close or open twice for the same address.
    if (syncFingerprintLink() && fingerprintLink) { checkIdentity(); scheduleScan(); return; }
    // Invalidate immediately, even if the router returns to accounts before the next frame.
    clearResources();
    if (redeemMount && currentKind() !== 'redeem') clearRedeem();
    if (state.useKey && currentKind() !== 'keys') clearUseKey();
    if (plans.key && currentKind() !== 'accounts') { plansFor(''); reconcilePlans([]); }
    if (userMails.key && currentKind() !== 'users') { userMailsFor(''); reconcileUserMails([]); }
    closeDialog(); checkIdentity(); scheduleScan();
  }
  for (const name of ['pushState', 'replaceState']) {
    const original = history[name];
    history[name] = function (...args) { const result = original.apply(this, args); onNavigation(); return result; };
  }
  window.addEventListener('popstate', onNavigation);
  window.addEventListener('hashchange', () => { if (fingerprintLink || fingerprintTarget()) onNavigation(); });
  window.addEventListener('resize', scheduleScan);
  window.addEventListener('storage', event => { if (event.key === 'auth_token' || event.key === null) { closeDialog(); checkIdentity(); scheduleScan(); } });
  window.addEventListener('pagehide', () => { pageHidden = true; stopCampaigns(); life.away = true; lifecycle(false); clearUseKey(); clearResources(); checkIdentity(); });
  window.addEventListener('pageshow', () => { pageHidden = false; resumeClaims(); resumeLists(); });
  document.addEventListener('submit', observeBalanceForm, true);
  // Foreground and back-cache events may arrive together. Recheck the visible list once.
  function resumeLists() {
    if (life.away && !document.hidden) { life.away = false; refreshUsers(); refreshPlans(); queueHearts(); }
    scheduleScan();
  }
  window.addEventListener('blur', () => { life.away = true; });
  window.addEventListener('focus', resumeLists);
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) { stopCampaigns(); life.away = true; lifecycle(false); return; }
    resumeClaims(); resumeLists();
  });
  scheduleScan();
})();
