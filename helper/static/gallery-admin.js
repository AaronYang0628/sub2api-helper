/* Group gallery administration. Browser receives selectable key IDs, never keys. */
'use strict';
(() => {
  const DEFAULT_PROMPT = '请生成一个精美、有创意、可交互的独立 HTML 或 SVG 作品。只输出完整代码，不使用外部资源。';
  const fields = ['name', 'model', 'key_id', 'api_format', 'reasoning_effort', 'interval_minutes', 'timeout_seconds', 'max_output_tokens', 'enabled'];
  // The largest output budget this Helper submits. It is an input bound of Helper's own, not a promise
  // that a gateway or a model accepts it: either may cap lower.
  const MAX_OUTPUT_TOKENS = 393216;
  // ``null`` leaves the limit parameter out of the request: the gateway or the model then decides.
  const budgetAllowed = value => value === null || (Number.isInteger(value) && value >= 1 && value <= MAX_OUTPUT_TOKENS);
  const BUDGET_UNSPECIFIED = '由网关决定（不传参数）';
  const BUDGET_INVALID = `最大输出 Token 应为 1～${MAX_OUTPUT_TOKENS} 的整数，或留空由网关决定。`;
  const BUDGET_UNKNOWN = `无法确认该配置的最大输出 Token。请「刷新分组」后再测试；仍未解决时，请在编辑中填写 1～${MAX_OUTPUT_TOKENS} 的整数或留空后保存。`;
  // The placeholder of a saved setup whose budget a response did not state.
  const BUDGET_UNCONFIRMED = '未能读取，保存时保持不变';
  // ``none`` is retired: it is no longer offered or submitted. Past runs keep the level they were
  // sent with, so history still renders it.
  // A level is shown exactly as it goes to the gateway, untranslated. ``default`` is the absence
  // of the parameter, not a value the gateway receives.
  const EFFORTS = ['default', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'];
  const DEFAULT_EFFORT = '不传参数';
  const CONFLICT_LABEL = '档位重复';
  // A saved setup without a matching successful test: it may neither switch its timer on nor newly
  // join a comparison. An absent flag means an older server, which is treated as tested.
  const UNTESTED_LABEL = '需测试';
  const UNTESTED_TITLE = '当前设置尚未通过测试生成：不能开启定时或新加入同题对比，可先「测试生成」。';
  const CUSTOM_MODEL = '__custom__';
  const MODEL_LIST_TTL = 5 * 60 * 1000;
  // A test is named by an opaque server token, not a configuration ID. It only ever goes into a path.
  const testID = value => typeof value === 'string' && /^[A-Za-z0-9_-]{1,64}$/.test(value) ? value : null;
  const conflictIDs = group => Array.isArray(group?.conflicts) ? group.conflicts.map(id).filter(value => value !== null) : [];
  const untestedIDs = config => Array.isArray(config?.untested) ? config.untested.map(id).filter(value => value !== null) : [];
  const conflictNames = conflicts => conflicts.map(value => `#${value}`).join('、');
  const selectableEffort = value => EFFORTS.includes(value) ? value : 'default';
  const needsTest = config => config?.test_required === true;
  // Where a model's listed levels come from. ``source`` qualifies the levels, never the model name.
  const effortSource = source => ({ gateway: '网关列出', catalog: '目录建议' })[source] || '建议';
  const id = value => (typeof value === 'number' || (typeof value === 'string' && /^[1-9][0-9]*$/.test(value)))
    && Number.isSafeInteger(Number(value)) && Number(value) > 0 ? Number(value) : null;
  function el(tag, attributes = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attributes)) {
      if (value === undefined || value === null) continue;
      if (key === 'class') node.className = value;
      else if (['value', 'disabled', 'checked', 'hidden', 'required'].includes(key)) node[key] = value;
      else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
      else node.setAttribute(key, String(value));
    }
    for (const child of children.flat(Infinity)) if (child !== undefined && child !== null && child !== false) node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    return node;
  }
  const icon = name => typeof window.helperIcon === 'function' ? window.helperIcon(name, 'helper-gallery-admin-icon') : null;
  const button = (text, action, classes = 'button', symbol) => el('button', { type: 'button', class: classes, onclick: action }, symbol ? icon(symbol) : null, el('span', {}, text));
  const toggleControl = (control, caption) => el('label', { class: 'helper-switch' }, control,
    el('span', { class: 'switch', 'aria-hidden': 'true' }, el('span', { class: 'switch-thumb' })), caption);
  const field = (label, control, hint) => el('label', { class: 'field' }, el('span', {}, label), control, hint ? el('small', {}, hint) : null);
  const input = (name, value, attributes = {}) => el('input', { class: 'input', name, value, ...attributes });
  const detailGroup = detail => detail && typeof detail.group === 'object' && detail.group !== null ? detail.group : null;
  function configPayload(group) {
    return Object.fromEntries(fields.flatMap(key => {
      // A budget goes back only as the server reported it. A setup whose budget this page never
      // received keeps its stored one: switching a timer on must not clear it.
      if (key === 'max_output_tokens' && !budgetAllowed(group[key])) return [];
      return [[key, key === 'reasoning_effort' ? selectableEffort(group[key]) : ['timeout_seconds', 'max_output_tokens'].includes(key) ? group[key] ?? null : group[key]]];
    }));
  }
  function errorText(error) { return error?.message || '操作未完成，请稍后重试。'; }
  function effortLabel(value) { return value == null || value === '' || value === 'default' ? DEFAULT_EFFORT : String(value); }
  function effortAdvice(row) {
    const levels = row?.effort_hint?.levels || row?.logged_efforts;
    if (!Array.isArray(levels)) return '';
    const shown = levels.filter(value => typeof value === 'string' && value).slice(0, 16);
    if (!shown.length) return '';
    // The levels are what that gateway listed at that moment. Nothing here claims one was applied,
    // and the saved level is left alone: choosing is the administrator's decision.
    return `本次请求为 ${effortLabel(row.reasoning_effort)}；该次网关列出的档位：${shown.join('、')}。可手动选择后再试，不会自动重试。`;
  }
  function logFormat(row, pretty = false) {
    const original = row.effort_hint?.api_format, format = original || row.api_format;
    const label = pretty ? ({ chat: 'Chat Completions', responses: 'Responses' }[format]) : format;
    return `${original ? '本次请求接口' : '当前接口'} ${label || '未知'}`;
  }
  function logResult(row) {
    if (row.status === 'success') return ['成功', 'pill green'];
    if (row.status === 'running') return ['进行中', 'pill blue'];
    // Match gallery.INTERRUPTED exactly; other failed attempts remain ordinary failures.
    return row.error === '生成已中断，结果未确认，本次请求不会自动重试' ? ['已中断', 'pill amber'] : ['生成失败', 'pill red'];
  }
  function logText(row) {
    const summary = row.summary, result = logResult(row)[0];
    const parts = [result === '生成失败' ? '失败' : result];
    if (summary?.status != null) parts.push(`HTTP ${summary.status}`);
    for (const key of ['type', 'code', 'request_id']) if (summary?.[key]) parts.push(`${key}=${summary[key]}`);
    return [`[${row.created_at}] 配置「${row.config_name || '未知'}」#${row.config_id}（分组 ${row.group_id}） 模型 ${row.model} · 思考强度 ${effortLabel(row.reasoning_effort)} · ${logFormat(row)} · 耗时 ${row.latency_ms == null ? '—' : `${row.latency_ms}ms`}`,
      `结果：${parts.join(' · ')}`, `原因：${row.error || '—'}`, `摘要：${summary?.message || '—'}`, ...(row.diagnostic ? [`诊断：${row.diagnostic}`] : []), ...(effortAdvice(row) ? [effortAdvice(row)] : [])].join('\n');
  }
  async function copyLogText(text) {
    try { await navigator.clipboard.writeText(text); return true; } catch (_) { /* unavailable or denied in this frame */ }
    const previous = document.activeElement;
    const area = el('textarea', { class: 'helper-gallery-log-copy-source', readonly: true, tabindex: '-1', value: text });
    document.body.append(area); area.select();
    try { return document.execCommand('copy'); } catch (_) { return false; }
    finally { area.remove(); previous?.focus({ preventScroll: true }); }
  }

  window.helperGalleryAdmin = function helperGalleryAdmin(container, { request } = {}) {
    if (!(container instanceof Element) || typeof request !== 'function') throw new TypeError('Gallery administration requires a container and request function');
    const state = { keys: [], optionsGroups: [], groups: [], timezone: 'Asia/Shanghai', defaultTimeout: 240, groupID: null, configID: null, saved: null, detail: null,
      catalogLoaded: false, catalogError: null, optionsLoaded: false, groupError: null, keyError: null, editorOpen: false, adding: false,
      dirty: false, busy: false, pendingEnabled: null, epoch: 0, destroyed: false, poll: null, polls: 0, pollConfig: null, viewer: null, controls: null,
      // ``testing``: the server's single generation slot is held by a test this page is not following.
      // ``testPoll`` reads the result of this page's test; ``slotPoll`` only watches the catalog.
      testing: false, test: null, testPoll: null, slotPoll: null, testPolls: 0 };
    // Model lists are read per (group, Key) and kept briefly. ``modelRead`` sequences those reads:
    // a reply that belongs to an earlier Key, group or form is dropped after its await, so it can
    // never overwrite what the administrator selected since.
    const modelCache = new Map(); let modelRead = 0;
    const comparison = { data: null, loaded: false, dirty: false, busy: false, pendingEnabled: null, revision: 0, poll: null, polls: 0, controls: null };
    // Detail reads are sequenced per configuration. A response that arrives after a newer read or
    // after a pause, save or delete for the same configuration is stale and is dropped, so it
    // cannot restore a schedule the administrator has just switched off.
    const detailReads = new Map(), runReads = new Map();
    const nextRead = (reads, configID) => { const sequence = (reads.get(configID) || 0) + 1; reads.set(configID, sequence); return sequence; };
    const readIsCurrent = (reads, configID, sequence) => reads.get(configID) === sequence;
    const supersedeReads = configID => { nextRead(detailReads, configID); nextRead(runReads, configID); };
    let attached = container.isConnected;
    const detachObserver = new MutationObserver(() => {
      if (container.isConnected) attached = true;
      else if (attached) destroy();
    });
    detachObserver.observe(document.body, { childList: true, subtree: true });
    const attachTimeout = setTimeout(() => { if (!container.isConnected) destroy(); }, 60000);
    container.classList.add('helper-gallery-admin');
    const feedback = el('p', { class: 'helper-gallery-admin-feedback', role: 'status', 'aria-live': 'polite' });
    const select = el('select', { class: 'input', name: 'gallery_group_id', 'aria-label': '选择要添加的分组', disabled: true });
    const refresh = button('刷新分组', () => loadCatalog(), 'button', 'refresh');
    const add = button('新增分组', () => openAdd(), 'button primary', 'plus');
    const groupCount = el('span', { class: 'caption' });
    const list = el('div', { class: 'helper-gallery-admin-list', role: 'list', 'aria-label': '已配置分组' });
    const optionsFeedback = el('p', { class: 'helper-gallery-admin-options', role: 'status' });
    const editorFeedback = el('p', { class: 'helper-gallery-admin-feedback', role: 'status', 'aria-live': 'polite' });
    const editorTitle = el('h3', {}, '新增分组');
    const editorClose = button('关闭编辑', () => closeEditor(), 'button ghost', 'x');
    const picker = field('上游分组', select, '选择官方分组目录中的分组。没有可用 API Key 时可查看，创建或启用对应分组 Key 后才能保存。');
    const configuration = el('div', { class: 'helper-gallery-admin-config' });
    const editor = el('section', { class: 'card helper-gallery-admin-editor', hidden: true },
      el('div', { class: 'card-header' }, editorTitle, editorClose), el('div', { class: 'card-body' }, picker, editorFeedback, configuration));
    const logs = { items: [], before: null, revision: 0, timezone: state.timezone };
    const logCount = el('span', { class: 'caption' }, '展开查看最近的生成记录');
    const logConfig = el('select', { class: 'input', 'aria-label': '配置', onchange: invalidateLogs }, el('option', { value: '' }, '全部配置'));
    const logFailures = el('input', { type: 'checkbox', checked: true, onchange: invalidateLogs });
    const logOutput = el('div', { class: 'overflow-x-auto' });
    const logFeedback = el('p', { class: 'helper-gallery-admin-feedback', role: 'status' });
    const copyFailures = button('复制全部失败', () => copyLogs(logs.items.filter(row => row.status === 'failed')), 'button small', 'clipboard');
    copyFailures.title = '复制当前已加载的所有失败记录'; copyFailures.disabled = true;
    const earlier = button('加载更早记录', () => loadLogs(logs.before), 'button small'); earlier.hidden = true;
    const logPanel = el('details', { class: 'card helper-gallery-logs' },
      el('summary', { class: 'card-header' }, el('div', {}, el('h2', {}, '生成日志'), logCount), icon('chevronRight')),
      el('div', { class: 'flex flex-wrap items-center justify-between gap-3 border-b border-gray-100 px-4 py-3 dark:border-dark-700/50 sm:px-6' },
        el('div', { class: 'helper-gallery-log-filters' }, field('配置', logConfig), el('label', { class: 'check-row' }, logFailures, '仅看失败')), copyFailures),
      logOutput, logFeedback, earlier);
    // Every expansion reads the first page again: a scheduled run may have finished while the
    // panel was closed, without any client-visible running state to invalidate the cache.
    logPanel.addEventListener('toggle', () => { if (logPanel.open) loadLogs(); });
    const gallery = el('div', { class: 'helper-gallery-admin-gallery' });
    const comparisonSummary = el('span', { class: 'caption' });
    const comparisonPanel = el('details', { class: 'card helper-gallery-comparison' },
      el('summary', { class: 'card-header' }, el('div', {}, el('h2', {}, '同题对比'), comparisonSummary), icon('chevronRight')));
    const comparisonBody = el('div', { class: 'card-body' }); comparisonPanel.append(comparisonBody);
    const previewPanel = el('details', { class: 'card helper-gallery-admin-preview' },
      el('summary', { class: 'card-header' }, el('h2', {}, '预览作品'), icon('chevronRight')), el('div', { class: 'card-body' }, gallery));
    previewPanel.addEventListener('toggle', () => { if (previewPanel.open) ensureViewer(); });
    container.replaceChildren(el('section', { class: 'card helper-gallery-admin-catalog' },
      el('div', { class: 'card-header' }, el('div', {}, el('h2', {}, '已配置分组'), groupCount), el('div', { class: 'button-group' }, refresh, add)),
      el('div', { class: 'card-body' }, feedback, optionsFeedback, list)), editor, logPanel, comparisonPanel, previewPanel);
    list.append(el('p', { class: 'caption', role: 'status' }, el('span', { class: 'spinner', 'aria-hidden': 'true' }), '正在读取已保存分组…'));

    function say(text, kind = '', target = state.editorOpen ? editorFeedback : feedback) {
      target.textContent = text; target.className = `helper-gallery-admin-feedback ${kind}`;
    }
    function current(epoch) { return !state.destroyed && epoch === state.epoch; }
    function liveKeys(groupID = state.groupID) { return state.keyError ? [] : state.keys.filter(key => id(key.group_id) === groupID); }
    function liveKey(keyID, groupID = state.groupID) { return liveKeys(groupID).some(key => id(key.id) === id(keyID)); }
    function formatDate(value, timeZone = state.timezone) {
      const date = new Date(value);
      if (!value || Number.isNaN(date.getTime())) return '等待调度';
      try { return date.toLocaleString('zh-CN', { timeZone, hour12: false }); }
      catch (_) { return date.toLocaleString('zh-CN', { hour12: false }); }
    }
    function availableGroups() { return state.optionsGroups.filter(group => !state.groups.some(saved => id(saved.group_id) === id(group.id))); }
    async function copyLogs(rows) {
      const copied = await copyLogText(rows.map(logText).join('\n\n'));
      if (!state.destroyed) say(copied ? `已复制 ${rows.length} 条诊断。` : '复制失败，请手动选择并复制日志。', copied ? 'success' : 'error', logFeedback);
    }
    function logRow(row) {
      const s = row.summary, [label, pill] = logResult(row);
      const cell = (...children) => el('td', { class: 'px-4 py-3 text-sm' }, ...children);
      const note = text => el('div', { class: 'caption' }, text);
      return el('tr', { class: 'transition-colors hover:bg-gray-50 dark:hover:bg-dark-700/40' },
        cell(el('time', { datetime: row.created_at, title: logs.timezone }, formatDate(row.created_at, logs.timezone))),
        cell(row.config_name || '未知', note(`${row.model} · ${effortLabel(row.reasoning_effort)} · ${logFormat(row, true)}`)),
        el('td', { class: 'whitespace-nowrap px-4 py-3 text-right text-sm tabular-nums text-gray-500 dark:text-gray-400' }, row.latency_ms == null ? '—' : `${row.latency_ms}ms`),
        cell(el('span', { class: pill }, label), s?.status != null ? note(`HTTP ${s.status}`) : null),
        // The diagnostic is rendered so a manual selection covers what the copy button would copy.
        cell([s?.type, s?.code].filter(Boolean).join(' / ') || '—', row.diagnostic ? note(row.diagnostic) : null),
        cell(row.error ? note(row.error) : null, el('div', { class: 'helper-gallery-log-message', title: s?.message || '网关未返回可识别的错误体' }, s?.message || '—'), effortAdvice(row) ? note(effortAdvice(row)) : null),
        cell(el('code', {}, s?.request_id || '—'), el('button', { class: 'button small ghost', type: 'button', title: '复制该条诊断', 'aria-label': '复制该条诊断', onclick: () => copyLogs([row]) }, icon('clipboard'))));
    }
    function logTable() {
      const th = text => el('th', { scope: 'col', class: 'px-4 py-3 text-left text-xs font-medium uppercase tracking-wider text-gray-500 dark:text-dark-400 whitespace-nowrap' }, text);
      return el('table', { class: 'w-full min-w-max divide-y divide-gray-200 dark:divide-dark-700', 'aria-label': '生成日志' },
        el('thead', { class: 'bg-gray-50 dark:bg-dark-800' }, el('tr', {}, ['时间', '配置', '耗时', '结果', '类型 / 代码', '摘要', 'Request ID'].map(th))),
        el('tbody', { class: 'divide-y divide-gray-200 bg-white dark:divide-dark-700 dark:bg-dark-900' }, logs.items.map(logRow)));
    }
    function invalidateLogs() {
      logs.revision++;
      if (logPanel.open) loadLogs();
    }
    function syncLogConfigs(changed = false) {
      const selected = logConfig.value;
      logConfig.replaceChildren(el('option', { value: '' }, '全部配置'), ...state.groups.map(g => el('option', { value: g.config_id }, `#${g.config_id} · ${g.name} · ${g.model}`)));
      if (findConfig(id(selected))) logConfig.value = selected;
      if (changed || selected !== logConfig.value) invalidateLogs();
    }
    async function loadLogs(before = null) {
      const revision = ++logs.revision;
      const query = new URLSearchParams({ failures: String(logFailures.checked), limit: '50' });
      if (logConfig.value) query.set('config_id', logConfig.value);
      if (before) query.set('before_id', before);
      else { logOutput.replaceChildren(); logs.items = []; logs.before = null; earlier.hidden = true; logCount.textContent = '正在读取…'; }
      copyFailures.disabled = true; earlier.disabled = true;
      say('正在读取生成日志…', '', logFeedback);
      try {
        const page = await request(`/gallery/logs?${query}`);
        if (state.destroyed || revision !== logs.revision) return;
        if (!Array.isArray(page?.items)) throw new Error('生成日志响应不兼容。');
        logs.timezone = page.timezone || state.timezone;
        logs.items = before ? logs.items.concat(page.items) : page.items; logs.before = page.next_before_id;
        const failed = logs.items.filter(row => row.status === 'failed').length;
        logCount.textContent = `最近 ${logs.items.length} 条 · 失败 ${failed} 条`;
        if (logs.items.length) logOutput.replaceChildren(logTable());
        say(logs.items.length ? '' : '没有符合条件的生成记录。', '', logFeedback);
        copyFailures.disabled = failed === 0; earlier.hidden = logs.before == null; earlier.disabled = false;
      } catch (error) {
        if (state.destroyed || revision !== logs.revision) return;
        if (before) {
          // A failed later page keeps the loaded rows and the cursor, so the same click retries it.
          copyFailures.disabled = !logs.items.some(row => row.status === 'failed'); earlier.hidden = !logs.before; earlier.disabled = false;
        } else logCount.textContent = '读取失败';
        say(`生成日志读取失败：${errorText(error)}`, 'error', logFeedback);
      }
    }
    const findConfig = configID => state.groups.find(config => id(config.config_id) === configID);
    const configPath = configID => `/gallery/configs/${configID}`;
    const generationActive = () => comparisonRunning() || state.groups.some(config => config.running);
    const canAdd = groupID => state.catalogLoaded && !state.catalogError && !state.groupError && state.optionsGroups.some(group => id(group.id) === groupID);
    function member(configID) {
      return comparison.loaded ? (comparison.data?.config?.config_ids || []).some(value => id(value) === configID)
        : findConfig(configID)?.comparison_member === true;
    }
    function openComparison() { comparisonPanel.open = true; comparisonPanel.scrollIntoView({ block: 'start' }); }
    function cell(label, ...children) { return el('div', { class: 'helper-gallery-admin-cell' }, el('span', { class: 'helper-gallery-admin-cell-label' }, label), ...children); }
    function renderRows() {
      if (!state.catalogLoaded) return;
      const byGroup = new Map();
      for (const config of state.groups) {
        const groupID = id(config.group_id);
        if (!byGroup.has(groupID)) byGroup.set(groupID, []);
        byGroup.get(groupID).push(config);
      }
      groupCount.textContent = `${byGroup.size} 个分组 · ${state.groups.length} 个模型配置`;
      const messages = [];
      if (state.groupError) messages.push(`分组目录暂不可用：${state.groupError}`);
      if (state.keyError) messages.push(`API Key 目录暂不可用：${state.keyError}。已有配置仍可查看和暂停。`);
      optionsFeedback.textContent = messages.join(' ');
      if (!state.groups.length) {
        const reason = state.groupError ? '上游分组目录暂不可用，请刷新后添加。' : state.keyError ? 'API Key 目录暂不可用，请刷新后确认可用的分组 Key。'
          : state.optionsLoaded && state.optionsGroups.length && !state.keys.length ? `已读取 ${state.optionsGroups.length} 个上游分组，尚无可用的分组 API Key。请在 sub2api 管理员普通用户的 API 密钥页创建或启用对应分组 Key。`
          : state.optionsLoaded && !state.optionsGroups.length ? '上游尚无分组，请先在 sub2api 创建分组。'
          : '点击“新增分组”，选择上游分组并保存模型设置。';
        list.replaceChildren(el('div', { class: 'helper-gallery-admin-empty' }, icon('inbox'), el('strong', {}, '还没有配置模型分组'), el('p', {}, reason)));
        return;
      }
      list.replaceChildren(...[...byGroup].map(([groupID, configs]) => {
        const official = state.optionsGroups.find(item => id(item.id) === groupID);
        const addModel = button('添加模型', () => openAdd(groupID), 'button small', 'plus');
        addModel.dataset.blocked = !canAdd(groupID);
        return el('article', { class: 'card helper-gallery-admin-group', role: 'listitem', 'data-gallery-group-id': groupID },
          el('div', { class: 'card-header' }, el('div', {}, el('h3', {}, official?.name || `分组 #${groupID}`), el('span', { class: 'caption' }, `上游分组 #${groupID} · ${configs.length} 个模型配置`)), addModel),
          el('div', { class: 'card-body' }, el('div', { class: 'helper-gallery-admin-list-head', 'aria-hidden': 'true' }, ['展示名称', '模型', 'API Key', '思考强度', '状态', '操作'].map(text => el('span', {}, text))), configs.map(renderConfig)));
      }));
      syncRowButtons();
    }
    function renderConfig(group) {
      const configID = id(group.config_id), groupID = id(group.group_id), key = liveKeys(groupID).find(item => id(item.id) === id(group.key_id));
      const conflicts = conflictIDs(group), conflictTitle = `旧的「关闭」思考强度现按「默认」使用，与配置 ${conflictNames(conflicts)} 重复；请选择不同思考强度后再生成。`;
      const unavailable = state.optionsLoaded && !state.keyError && !key;
      const status = el('div', { class: 'helper-gallery-admin-row-status' });
      if (group.running) status.append(el('span', { class: 'pill blue' }, '生成中'));
      if (conflicts.length) status.append(el('span', { class: 'pill amber', title: conflictTitle }, CONFLICT_LABEL));
      if (needsTest(group)) status.append(el('span', { class: 'pill amber', title: UNTESTED_TITLE }, UNTESTED_LABEL));
      if (member(configID)) status.append(button(`同题${comparison.data?.config?.enabled ? '运行中' : '已暂停'}`, openComparison, 'button link'));
      else if (!group.running) status.append(el('span', { class: `pill ${group.enabled ? 'green' : ''}` }, group.enabled ? '独立定时' : '已暂停'));
      const edit = button('编辑', () => openEditor(group), 'button small', 'edit'); edit.setAttribute('aria-label', `编辑配置 #${configID} ${group.model}`);
      const view = button('作品', () => showPreview(configID), 'button small ghost', 'grid'); view.setAttribute('aria-label', `查看配置 #${configID} 的作品`);
      // A test is allowed for any saved setup, including a comparison member or one that still
      // needs a test: it is how the latter is resolved. Only the shared slot and a dead Key stop it.
      const test = button('测试生成', () => openTest(group), 'button small ghost', 'sparkles'); test.dataset.testConfig = configID;
      const actions = el('div', { class: 'helper-gallery-admin-row-actions' }, edit, view, test);
      if (!member(configID)) {
        const run = button('生成一轮', () => runRow(group), 'button small ghost', 'play');
        run.dataset.runConfig = configID;
        if (conflicts.length) run.title = conflictTitle;
        actions.append(run);
        if (group.enabled) actions.append(button('暂停', () => pauseRow(group), 'button small ghost', 'clock'));
      }
      const remove = button('删除', () => deleteConfig(group), 'button small ghost');
      remove.dataset.blocked = !!group.running || member(configID);
      if (remove.dataset.blocked === 'true') remove.title = '请等生成结束并退出同题配置后再删除。';
      actions.append(remove);
      return el('div', { class: 'helper-gallery-admin-row', 'data-gallery-config-id': configID, 'data-editing': state.editorOpen && configID === state.configID },
        cell('展示名称', el('strong', {}, group.name || `配置 #${configID}`), el('small', {}, `配置 #${configID}`)),
        cell('模型', el('span', { class: 'helper-gallery-admin-model' }, group.model || '未设置'), el('small', {}, group.api_format === 'responses' ? 'Responses' : 'Chat Completions')),
        cell('API Key', el('span', {}, key?.name || `Key #${group.key_id}`), unavailable ? el('small', { class: 'helper-gallery-admin-error' }, '当前不可用') : state.keyError ? el('small', {}, '名称暂不可用') : null),
        cell('思考强度', el('span', {}, effortLabel(group.reasoning_effort))), cell('状态', status), actions);
    }
    const blockedConfig = configID => conflictIDs(findConfig(configID)).length > 0;
    // The server allows one generation at a time. Besides a standalone run or a comparison round,
    // a test holds that slot, here or in another session.
    const testLive = () => ['submitting', 'running'].includes(state.test?.phase);
    const slotBusy = () => generationActive() || state.testing || testLive();
    function canRun(configID) {
      const config = findConfig(configID);
      // A legacy ``none`` setup that now equals a sibling's is never requested from here.
      // An untested setup may still run by hand: the test gates the timer and new comparison
      // members, not a deliberate single round.
      return !!config && !slotBusy() && !member(configID) && !blockedConfig(configID) && !(state.configID === configID && state.dirty) && liveKey(config.key_id, id(config.group_id));
    }
    function canTest(configID) {
      const config = findConfig(configID);
      return !!config && !slotBusy() && liveKey(config.key_id, id(config.group_id));
    }
    function syncRowButtons() {
      for (const control of list.querySelectorAll('button')) {
        control.disabled = state.busy || comparison.busy || control.dataset.blocked === 'true'
          || (control.dataset.runConfig && !canRun(id(control.dataset.runConfig)))
          || (control.dataset.testConfig && !canTest(id(control.dataset.testConfig)));
      }
    }
    function closeEditor(force = false) {
      if (!force && (state.busy || comparison.busy)) return false;
      if (!force && state.dirty && !confirm('放弃此配置尚未保存的修改？')) return false;
      state.epoch++; state.groupID = null; state.configID = null; state.saved = null; state.detail = null;
      state.editorOpen = false; state.adding = false; state.dirty = false; state.controls = null;
      modelRead++;
      editor.hidden = true; configuration.replaceChildren(); editorFeedback.textContent = ''; renderRows(); syncControls();
      return true;
    }
    function openAdd(groupID = null) {
      if (state.busy || comparison.busy || !state.catalogLoaded || state.catalogError || state.groupError || !(groupID ? canAdd(groupID) : availableGroups().length) || !closeEditor()) return;
      state.editorOpen = true; state.adding = true; editor.hidden = false; picker.hidden = false; editorTitle.textContent = '新增分组';
      const choices = groupID ? state.optionsGroups.filter(group => id(group.id) === groupID) : availableGroups();
      select.replaceChildren(el('option', { value: '' }, '选择要添加的分组'), ...choices.map(group => el('option', { value: id(group.id) }, `${group.name || `分组 #${group.id}`} · #${group.id}`)));
      configuration.replaceChildren(el('p', { class: 'caption' }, '选择一个上游分组后，设置该组使用的模型、API Key 与思考强度。'));
      if (groupID) { select.value = String(groupID); chooseGroup(); picker.hidden = true; editorTitle.textContent = `添加模型 · ${choices[0].name || `分组 #${groupID}`}`; }
      syncControls(); editor.scrollIntoView({ block: 'start' }); (groupID ? state.controls.model : select).focus();
    }
    async function openEditor(group) {
      const configID = id(group.config_id), groupID = id(group.group_id);
      if (state.busy || comparison.busy) return;
      if (state.editorOpen && state.configID === configID) { editor.scrollIntoView({ block: 'start' }); return; }
      if (!closeEditor()) return;
      state.editorOpen = true; state.adding = false; state.configID = configID; state.groupID = groupID; editor.hidden = false; picker.hidden = true;
      editorTitle.textContent = `编辑配置 #${configID} · ${group.model}`;
      configuration.replaceChildren(el('p', { class: 'caption', role: 'status' }, '正在读取已保存的模型设置…'));
      const epoch = state.epoch; renderRows(); editor.scrollIntoView({ block: 'start' });
      try {
        await readDetail(epoch, true);
      } catch (error) { if (current(epoch)) { configuration.replaceChildren(); say(errorText(error), 'error'); } }
    }
    async function pauseRow(config) {
      const configID = id(config.config_id);
      if (state.busy || comparison.busy || member(configID)) return;
      state.busy = true; syncControls();
      try {
        const detail = await request(`${configPath(configID)}/pause`, 'POST', {});
        if (state.destroyed) return;
        const group = detailGroup(detail); if (!group || id(group.config_id) !== configID || id(group.group_id) !== id(config.group_id)) throw new Error('配置响应不兼容，请刷新后查看状态。');
        // Only an applied write outruns earlier reads. A failed pause leaves them valid, so the
        // active run keeps being polled instead of ending on a response that is no longer stale.
        supersedeReads(configID);
        updateCatalogGroup(group);
        followRun(group, true);
        if (state.configID === configID) { state.saved = group; if (!state.dirty) drawConfiguration(group, true); }
        say('自动生成已暂停。', 'success');
      } catch (error) { if (!state.destroyed) say(errorText(error), 'error'); }
      finally { if (!state.destroyed) { state.busy = false; syncControls(); } }
    }
    async function deleteConfig(config) {
      const configID = id(config.config_id);
      if (state.busy || comparison.busy || config.running || member(configID)) return;
      const dirtyWarning = state.configID === configID && state.dirty ? '未保存的修改也会丢失。' : '';
      if (!confirm(`删除配置 #${configID}（${config.model}）？将同时删除该配置下的全部历史作品，且不可恢复。${dirtyWarning}`)) return;
      state.busy = true; syncControls();
      try {
        await request(configPath(configID), 'DELETE');
        if (state.destroyed) return;
        state.groups = state.groups.filter(item => id(item.config_id) !== configID);
        syncLogConfigs(true);
        if (state.configID === configID) closeEditor(true); else renderRows();
        comparisonChoices(chosenComparisonConfigs().filter(value => value !== configID));
        try {
          // The comparison is re-read here first; its fresh answer already reflects the deletion.
          await readComparison(comparison.revision, !comparison.dirty); await refreshConflicts(false); await refreshGallery();
          if (!state.destroyed) say('配置和历史作品已删除。', 'success');
        } catch (_) {
          if (!state.destroyed) say('配置和历史作品已删除，但预览或同题列表未能刷新。请刷新分组。');
        }
      } catch (error) { if (!state.destroyed) say(errorText(error), 'error'); }
      finally { if (!state.destroyed) { state.busy = false; syncControls(); } }
    }
    async function ensureViewer() {
      if (!state.viewer && typeof window.helperGallery === 'function') {
        // ``onTest`` exists only here, in the administration console. The public gallery never
        // receives it, so a visitor has no way to start a paid request.
        state.viewer = window.helperGallery(gallery, { request, timezone: state.timezone, onTest: testFromWork });
      }
      await state.viewer?.ready;
    }
    async function showPreview(configID) {
      previewPanel.open = true; previewPanel.scrollIntoView({ block: 'start' }); await ensureViewer();
      if (!state.destroyed) state.viewer?.focusSource?.(configID);
    }
    function stopPolling() { clearTimeout(state.poll); state.poll = null; state.polls = 0; state.pollConfig = null; }
    function followRun(group, rearm = false) {
      // A detail that reports an active standalone run must be read again until it ends: the single
      // generation slot keeps every run button disabled until a read observes the finished state.
      // Runs started by the scheduler are only noticed when such a detail arrives.
      const configID = id(group?.config_id);
      if (!configID || !group.running || member(configID) || (!rearm && state.pollConfig === configID)) return;
      stopPolling(); pollGeneration(group);
    }
    function destroy() { state.destroyed = true; state.epoch++; comparison.revision++; modelRead++; stopPolling(); clearTimeout(comparison.poll); clearTimeout(state.testPoll); clearTimeout(state.slotPoll); clearTimeout(attachTimeout); detachObserver.disconnect(); closeTest(true); state.viewer?.destroy?.(); }
    function comparisonMember() { return member(state.configID); }
    function modelValue(controls = state.controls) { return controls.customMode ? controls.custom.value : controls.model.value; }
    // A number field as a request carries it: ``null`` when left empty, ``undefined`` when it holds
    // something that is not a valid number of its range. The browser's verdict is read first, because
    // an unfinished entry such as ``-`` reads as an empty value as well: it is never a clearing.
    const numberValue = control => !control.validity.valid ? undefined : control.value.trim() === '' ? null : control.valueAsNumber;
    // The call's setup as the form on screen holds it, saved or not. A test and a save both take it
    // from here, so the budget they send is the same, and a pass matches what is then saved.
    function formSetup(controls) {
      return { model: modelValue(controls).trim(), key_id: id(controls.key.value), api_format: controls.format.value === 'responses' ? 'responses' : 'chat',
        reasoning_effort: controls.effort.value, timeout_seconds: numberValue(controls.timeout), max_output_tokens: numberValue(controls.budget) };
    }
    // What the form would test right now: the draft on screen, saved or not. Null means it cannot
    // be sent; the button is then disabled rather than the request being corrected silently.
    function testDraft() {
      const controls = state.controls;
      if (!controls || !state.groupID) return null;
      const setup = formSetup(controls), timeout = setup.timeout_seconds;
      // The test button is no form submission, so no browser validation runs for it: an unfinished or
      // out-of-range budget is refused here, like a timeout that cannot be sent. So is one a response
      // did not state: an empty field then is not yet the administrator's decision.
      if (!setup.model || !liveKey(controls.key.value) || timeout === undefined || (timeout !== null && (!Number.isInteger(timeout) || timeout < 30 || timeout > 900)) || controls.budgetUnconfirmed || !budgetAllowed(setup.max_output_tokens)) return null;
      return { config_id: state.adding ? null : state.configID, group_id: state.groupID, ...setup };
    }
    function syncControls() {
      const controls = state.controls;
      const busy = state.busy || comparison.busy;
      select.disabled = busy || !select.options.length;
      refresh.disabled = busy;
      add.disabled = busy || !state.catalogLoaded || !!state.catalogError || !state.optionsLoaded || !!state.groupError || !availableGroups().length;
      editorClose.disabled = busy;
      syncRowButtons();
      syncComparison();
      // While the dialog waits for its confirmation, the reason it cannot start may have changed.
      if (state.test?.phase === 'ready') paintTest();
      if (!controls) return;
      const member = comparisonMember();
      const conflicts = conflictIDs(state.saved), untested = needsTest(state.saved);
      controls.fieldset.disabled = busy;
      controls.save.disabled = busy || !liveKey(controls.key.value) || (state.adding && !canAdd(state.groupID));
      controls.run.hidden = member; controls.switch.hidden = member; controls.intervalField.hidden = member; controls.scheduleNote.hidden = member;
      controls.costNote.textContent = member ? '此处可修改模型、Key、生成超时与最大输出 Token；同题对比沿用各配置已保存的超时与输出上限，提示词和生成间隔请在上方设置。' : '生成会实际调用所选模型并消耗该分组 Key 的额度。单独生成使用「同题对比」已保存的统一提示词，未保存过时用默认提示词。';
      // The conflict is read from the saved setup: an unsaved edit may be about to resolve it.
      controls.conflictNote.textContent = conflicts.length ? `旧的「关闭」思考强度现按「默认」使用，与配置 ${conflictNames(conflicts)} 的模型、Key、接口格式和档位重复。此配置不会自动或手动生成，也不会参与同题轮次；请选择不同思考强度后保存。` : '';
      controls.run.disabled = busy || member || !state.saved || state.dirty || slotBusy() || !liveKey(state.saved.key_id) || conflicts.length > 0;
      // An untested setup cannot switch its timer on. Switching off stays available, like pausing.
      controls.toggle.disabled = busy || member || !state.saved || (!state.saved.enabled && (state.dirty || !liveKey(state.saved.key_id) || conflicts.length > 0 || untested));
      controls.toggle.checked = typeof state.pendingEnabled === 'boolean' ? state.pendingEnabled : state.saved?.enabled === true;
      controls.toggleLabel.textContent = state.saved?.enabled ? '自动生成已开启' : '自动生成已暂停';
      controls.status.replaceChildren(
        el('span', { class: `pill ${state.saved?.running || member ? 'blue' : state.saved?.enabled ? 'green' : ''}` }, state.saved?.running ? '正在生成' : member ? '参与同题对比' : state.saved?.enabled ? '定时已开启' : '已暂停'),
        ...(conflicts.length ? [el('span', { class: 'pill amber', title: controls.conflictNote.textContent }, CONFLICT_LABEL)] : []),
        ...(untested ? [el('span', { class: 'pill amber', title: UNTESTED_TITLE }, UNTESTED_LABEL)] : []),
        el('span', { class: 'caption' }, conflicts.length ? '此配置不会自动或手动生成，直到保存不同的思考强度。' : member ? '使用上方的统一提示词与定时设置，不再单独生成。' : untested ? '当前设置尚未通过测试生成：开启定时或新加入同题对比前，请先「测试生成」。' : state.saved?.enabled ? `下次生成：${formatDate(state.saved.next_at)} · ${state.timezone}` : '关闭定时后仍可手动生成一轮。'));
      // The test uses the draft on screen, so it is offered for an untested or unsaved setup alike.
      // Only the shared generation slot withholds it, and the reason is stated instead of hidden.
      controls.test.disabled = busy || testLive() || generationActive() || state.testing || !testDraft();
      // A number field that is unfinished or out of range is the other reason a draft cannot be sent.
      // Saving is stopped by the browser with its own message; the test is a plain button, so the
      // reason is stated here instead of being hidden behind a disabled button.
      const unfinished = [controls.timeout, controls.budget].some(control => numberValue(control) === undefined);
      controls.budget.placeholder = controls.budgetUnconfirmed ? BUDGET_UNCONFIRMED : BUDGET_UNSPECIFIED;
      controls.testNote.textContent = testLive() ? '测试进行中，结果在对话框中显示。' : generationActive() ? '有作品正在生成，结束后可以测试。' : state.testing ? '另一处正在测试生成，结束后可以测试。'
        : unfinished ? '生成超时或最大输出 Token 无效：修正或清空后才能测试或保存。'
        : controls.budgetUnconfirmed ? '未能读到该配置的最大输出 Token：保存时保持原值不变，填写或清空后才能测试。' : '';
      const latestFailed = state.detail?.works?.[0]?.status === 'failed' && String(state.detail.works[0].error || '') === String(state.saved?.last_error || '') ? state.detail.works[0] : null;
      controls.lastError.textContent = state.saved?.last_error ? `最近生成失败：${String(state.saved.last_error)}${latestFailed?.diagnostic ? `（诊断：${String(latestFailed.diagnostic)}）` : ''}${latestFailed?.summary?.request_id ? ` · Request ID ${latestFailed.summary.request_id}` : ''}` : '';
      const hint = latestFailed?.effort_hint;
      const matches = hint && state.configID === id(latestFailed.config_id) && state.groupID === id(latestFailed.group_id)
        && modelValue(controls).trim() === latestFailed.model && id(controls.key.value) === hint.key_id && controls.format.value === hint.api_format;
      if (matches) controls.lastError.textContent += ` · ${effortAdvice(latestFailed)}`;
      controls.keyHint.textContent = state.keyError ? 'API Key 目录暂不可用。请刷新后保存；已有定时任务仍可直接暂停。' : !liveKey(controls.key.value)
        ? '此分组尚无可用 API Key。请到 sub2api 管理员普通用户的 API 密钥页创建或启用对应分组 Key，再刷新。已有定时任务仍可暂停。'
        : state.dirty ? '有未保存的设置。保存后即可使用新配置生成。' : '密钥内容仅由服务端读取，不会发送到浏览器。';
    }
    function updateCatalogGroup(group) {
      const index = state.groups.findIndex(item => id(item.config_id) === id(group.config_id));
      const previous = state.groups[index];
      if (index < 0) state.groups.push(group); else state.groups[index] = group;
      if (!previous || previous.name !== group.name || previous.model !== group.model) syncLogConfigs();
      if (previous?.running && !group.running) invalidateLogs();
      renderRows();
    }
    // Fields another session, the scheduler or a finished test can change. A row keeps its own
    // values; only these follow a fresh catalog, and the form on screen is never redrawn.
    function takeCatalog(catalog) {
      state.testing = catalog.testing === true && !testLive();
      for (const summary of catalog.groups) {
        const index = state.groups.findIndex(item => id(item.config_id) === id(summary?.config_id));
        if (index < 0) continue;
        const paired = { conflicts: conflictIDs(summary), next_at: summary.next_at ?? null, comparison_next_at: summary.comparison_next_at ?? null,
          test_required: summary.test_required === true, running: summary.running === true, last_error: summary.last_error ?? null };
        if (state.groups[index].running && !paired.running) invalidateLogs();
        state.groups[index] = { ...state.groups[index], ...paired };
        if (id(state.saved?.config_id) === id(summary.config_id)) state.saved = { ...state.saved, ...paired };
      }
    }
    // A conflict is decided by a pair of setups: saving or deleting the other configuration
    // changes this row's answer too, so every saved row is re-read, not only the edited one.
    // The saved comparison is re-read as well, without redrawing its form, so an unsaved draft stays.
    async function refreshConflicts(rereadComparison = true) {
      try {
        const catalog = await request('/gallery');
        if (state.destroyed || !Array.isArray(catalog?.groups)) return;
        takeCatalog(catalog);
        // A failed comparison read must not skip the rows: they already hold the server's answer.
        if (rereadComparison) await readComparison(comparison.revision).catch(() => {});
        if (state.destroyed) return;
        renderRows(); comparisonChoices(); syncControls();
      } catch (_) { /* The next refresh or save shows the server's answer, which still refuses a blocked run. */ }
      followTest();
    }
    // A test this page is not following holds the single generation slot until the server says
    // otherwise. Only the catalog is read here, the same light read a save uses; the page is not
    // locked while waiting, and nothing is ever sent.
    function followTest() {
      clearTimeout(state.slotPoll);
      if (state.destroyed || !state.testing || testLive()) return;
      state.slotPoll = setTimeout(async () => {
        state.slotPoll = null;
        if (state.destroyed || !container.isConnected) return;
        if (state.busy || comparison.busy) { followTest(); return; }
        try {
          const catalog = await request('/gallery');
          if (state.destroyed || !Array.isArray(catalog?.groups)) return;
          takeCatalog(catalog);
          if (state.destroyed) return;
          renderRows(); syncControls();
          const running = state.groups.find(config => config.running);
          if (running) followRun(running);
        } catch (_) { /* The next read or a manual refresh answers again. */ }
        // Bounded like the other polls: a slot that never clears is left to a manual refresh.
        if (state.testing) { if (state.testPolls++ < 320) followTest(); }
        else state.testPolls = 0;
      }, 3000);
    }
    function comparisonRunning() { return comparison.data?.config?.running === true || comparison.data?.round?.status === 'running'; }
    function comparisonEligible(configID) {
      const group = findConfig(configID);
      return !!group && typeof group.model === 'string' && !!group.model.trim() && liveKey(group.key_id, id(group.group_id));
    }
    function chosenComparisonConfigs() { return [...(comparison.controls?.choices.querySelectorAll('input:checked') || [])].map(control => id(control.value)).filter(Boolean); }
    function comparisonSay(text, kind = '') {
      const target = comparison.controls?.feedback;
      if (target) { target.textContent = text; target.className = `helper-gallery-admin-feedback ${kind}`; }
    }
    function comparisonChoices(selected = chosenComparisonConfigs()) {
      const controls = comparison.controls; if (!controls) return;
      const choices = new Map(state.groups.map(group => [id(group.config_id), group]));
      for (const configID of selected) if (!choices.has(configID)) choices.set(configID, { name: `配置 #${configID}` });
      controls.choices.replaceChildren(...[...choices].map(([configID, group]) => {
        const checkbox = input('gallery_comparison_config_ids', configID, { type: 'checkbox', checked: selected.includes(configID) }); checkbox.className = '';
        return el('label', { class: 'check-chip' }, checkbox, el('span', {}, `${group.name || '模型配置'} · ${group.model || '尚未配置模型'} · #${configID}${comparisonEligible(configID) ? '' : '（当前不可用）'}${conflictIDs(group).length ? `（${CONFLICT_LABEL}）` : ''}${needsTest(group) ? `（${UNTESTED_LABEL}）` : ''}`));
      }));
      syncComparison();
    }
    // Configurations chosen in the form that still need a test and are not saved members: they may
    // not be added to a comparison. A saved member stays selectable so it can be removed.
    function joiningUntested(selected = chosenComparisonConfigs()) {
      const saved = comparison.data?.config?.config_ids || [];
      return selected.filter(configID => needsTest(findConfig(configID)) && !saved.includes(configID));
    }
    function syncComparison() {
      const controls = comparison.controls; if (!controls) return;
      const groups = chosenComparisonConfigs(), valid = groups.length >= 2 && groups.length <= 32 && groups.every(comparisonEligible);
      const config = comparison.data?.config, busy = comparison.busy || state.busy;
      // The server names the saved participants whose converted legacy ``none`` setup equals a
      // sibling's: they are never requested, so the round shows no next run either.
      const blocked = conflictIDs(config);
      // The same for saved participants whose current setup has not passed a test: the server
      // refuses the round and the timer, so they are not requested from here either.
      const untested = untestedIDs(config), joining = joiningUntested(groups);
      const running = comparisonRunning(), round = comparison.data?.round;
      comparisonSummary.textContent = config ? `${(config.config_ids || []).length} 个参与配置 · ${config.enabled ? '定时已开启' : '定时已暂停'}${running ? ' · 本轮正在生成' : ''}${blocked.length ? ` · ${CONFLICT_LABEL}` : ''}${untested.length ? ` · ${UNTESTED_LABEL}` : ''}` : '共用一个提示词比较不同配置的模型；保存后可开启定时。';
      controls.fields.disabled = busy || !comparison.loaded;
      controls.prompt.disabled = controls.interval.disabled = running;
      // An untested configuration cannot be checked. One already checked, saved or not, stays
      // enabled so it can be unchecked again.
      for (const checkbox of controls.choices.querySelectorAll('input')) checkbox.disabled = running || (!comparisonEligible(id(checkbox.value)) && !checkbox.checked) || (needsTest(findConfig(id(checkbox.value))) && !checkbox.checked);
      controls.stop.hidden = round?.status !== 'running' || !id(round.id);
      controls.stop.disabled = busy || !comparison.loaded || controls.stop.hidden;
      controls.save.disabled = busy || running || !comparison.loaded || !valid || joining.length > 0;
      controls.run.disabled = busy || !config || comparison.dirty || slotBusy() || blocked.length > 0 || untested.length > 0 || !(config.config_ids || []).every(value => comparisonEligible(id(value)));
      controls.clear.hidden = !config; controls.clear.disabled = busy || comparisonRunning();
      controls.toggle.disabled = busy || !config || (!config.enabled && (running || comparison.dirty || blocked.length > 0 || untested.length > 0 || joining.length > 0 || !(config.config_ids || []).every(value => comparisonEligible(id(value)))));
      controls.toggle.checked = typeof comparison.pendingEnabled === 'boolean' ? comparison.pendingEnabled : config?.enabled === true;
      controls.toggleLabel.textContent = config?.enabled ? '同题定时已开启' : '同题定时已暂停';
      controls.count.textContent = `已选 ${groups.length} 个配置 · 至少选择 2 个有可用 Key 的模型配置，可来自同一分组。`;
      controls.conflictHint.textContent = blocked.length ? `配置 ${conflictNames(blocked)} 的旧「关闭」思考强度现按「默认」使用，与同分组另一配置的模型、Key、接口格式和档位重复；本轮不会生成，也不会开启定时。请调整参测配置，或为其选择不同思考强度。` : '';
      // Both can hold at once: saved members waiting for a test, and a chosen setup that may not join.
      controls.untestedHint.textContent = [
        untested.length ? `配置 ${conflictNames(untested)} 的当前设置尚未通过测试生成，本轮不会生成，也不会开启定时。请先为其「测试生成」，或将其移出参测配置。` : '',
        joining.length ? `配置 ${conflictNames(joining)} 尚未通过测试生成，不能新加入同题对比：请先为其「测试生成」，或取消勾选。` : '',
      ].filter(Boolean).join(' ');
      const items = Array.isArray(round?.items) ? round.items : [];
      const finished = items.filter(item => ['success', 'failed'].includes(item.status)).length;
      const interrupted = items.filter(item => item.status === 'interrupted').length;
      // The status line and the round list follow the shared data only. Standalone run polling calls
      // this on every tick; re-rendering here would close an opened round each time. Only the
      // displayed fields take part, never the preview bodies the items also carry.
      const paint = JSON.stringify([comparisonRunning(), config?.enabled, config?.next_at, blocked, untested, state.timezone, round?.id, round?.status, items.map(item => [item.name, item.group_id, item.model, item.reasoning_effort, item.status])]);
      if (paint === comparison.painted) return;
      comparison.painted = paint;
      controls.status.replaceChildren(el('span', { class: `pill ${comparisonRunning() ? 'blue' : config?.enabled ? 'green' : ''}` }, comparisonRunning() ? '本轮正在生成' : config?.enabled ? '同题定时已开启' : '同题定时已暂停'),
        ...(blocked.length ? [el('span', { class: 'pill amber' }, CONFLICT_LABEL)] : []),
        ...(untested.length ? [el('span', { class: 'pill amber', title: controls.untestedHint.textContent }, UNTESTED_LABEL)] : []),
        el('span', { class: 'caption' }, blocked.length ? '参测配置的旧「关闭」档位与同分组另一配置重复，本轮不会按定时生成；请调整参测配置或为其选择不同档位。' : untested.length ? '参测配置的当前设置尚未通过测试生成，本轮不会按定时生成；请先为其测试，或将其移出参测配置。' : config?.enabled ? `下次同题对比：${formatDate(config.next_at)}` : running ? '定时已暂停；终止本轮后可修改同题设置。' : '定时已暂停，仍可手动生成一轮。'));
      const open = controls.round.querySelector('details')?.open;
      const progress = interrupted ? `已中断 ${interrupted} 项 · 成功 ${items.filter(item => item.status === 'success').length} / ${items.length}` : `已结束 ${finished} / ${items.length}`;
      controls.round.replaceChildren(...(round ? [el('details', { class: 'helper-gallery-admin-round-details', open: open ? '' : null }, el('summary', { class: 'caption' }, `最近一轮 #${round.id} · ${progress}`), el('div', { class: 'helper-gallery-comparison-items' }, items.map(item => {
        const names = { queued: '等待生成', running: '正在生成', success: '已完成', failed: '生成失败', interrupted: '已中断' };
        return el('div', { class: 'helper-gallery-comparison-item' }, el('span', {}, `${item.name || `分组 #${item.group_id}`} · ${item.model || '未设置模型'} · 思考强度 ${effortLabel(item.reasoning_effort)}`), el('span', { class: `pill ${item.status === 'success' ? 'green' : ['failed', 'interrupted'].includes(item.status) ? 'red' : ''}` }, names[item.status] || '等待结果'));
      })))] : []));
    }
    function drawComparison() {
      const config = comparison.data?.config;
      const prompt = el('textarea', { class: 'input', name: 'gallery_comparison_prompt', rows: 5, required: true, maxlength: 8000 }, config?.prompt || DEFAULT_PROMPT);
      const interval = input('gallery_comparison_interval', config?.interval_minutes ?? 30, { type: 'number', min: 5, max: 1440, step: 1, required: true });
      const choices = el('div', { class: 'helper-gallery-comparison-groups' });
      const count = el('p', { class: 'caption' });
      const save = el('button', { type: 'submit', class: 'button primary' }, '保存同题设置');
      const run = button('同题生成一轮', () => runComparison(), 'button', 'play');
      const stop = button('终止本轮', stopComparison, 'button danger');
      const clear = button('退出同题配置', async () => {
        if (!comparison.data?.config || comparison.busy || state.busy || !confirm('退出同题配置？门户将按分组权限展示所有配置的保留作品，各模型恢复原本的独立定时设置。')) return;
        await mutateComparison('DELETE', '', undefined, '已退出同题配置，作品已保留。');
      }, 'button ghost', 'x');
      const toggle = input('gallery_comparison_enabled', '', { type: 'checkbox', checked: config?.enabled === true }); toggle.className = '';
      const toggleLabel = el('span'); toggle.addEventListener('change', () => toggleComparison(toggle.checked));
      const feedback = el('p', { class: 'helper-gallery-admin-feedback', role: 'status', 'aria-live': 'polite' });
      const conflictHint = el('p', { class: 'caption helper-gallery-admin-conflict', role: 'status' });
      const untestedHint = el('p', { class: 'caption helper-gallery-admin-untested', role: 'status' });
      const status = el('div', { class: 'helper-gallery-admin-status', role: 'status' }), round = el('div', { class: 'helper-gallery-comparison-round' });
      const fields = el('fieldset', { class: 'helper-gallery-admin-fields' }, el('div', { class: 'field' }, el('span', {}, '参与配置'), choices), count,
        el('p', { class: 'caption' }, '保存后，门户只展示已勾选配置的作品，暂停同题定时不改变名单。取消勾选不会删除作品，也不会关闭该配置的独立定时。'),
        field('统一提示词', prompt, '所有选中的模型配置收到完全相同的提示词，并保留各自的模型与 Key。此提示词会随作品向用户展示。'),
        field('同题生成间隔（分钟）', interval, '默认 30 分钟；首次保存保持暂停。'),
        el('div', { class: 'helper-gallery-admin-actions' }, el('div', { class: 'button-group' }, save, run, stop, clear), toggleControl(toggle, toggleLabel)),
        el('p', { class: 'caption' }, '每轮会调用所选配置的模型并消耗额度。智商检测菜单上线后才执行定时生成；参与配置的单独定时和手动生成会停用。'));
      const form = el('form', { class: 'helper-gallery-comparison-form' }, status, conflictHint, untestedHint, fields, feedback, round);
      const changed = event => { if (event.target !== toggle) { comparison.dirty = true; syncComparison(); } };
      form.addEventListener('input', changed); form.addEventListener('change', changed);
      form.addEventListener('submit', async event => {
        event.preventDefault(); if (comparison.busy || state.busy || !comparison.loaded || comparisonRunning()) return;
        const config_ids = chosenComparisonConfigs(), text = prompt.value.trim(), minutes = Number(interval.value), joining = joiningUntested(config_ids);
        if (joining.length) { comparisonSay(`配置 ${conflictNames(joining)} 尚未通过测试生成，不能新加入同题对比：请先为其「测试生成」，或取消勾选。`, 'error'); return; }
        if (config_ids.length < 2 || config_ids.length > 32 || !config_ids.every(comparisonEligible) || !text || new TextEncoder().encode(text).length > 16000 || !Number.isInteger(minutes) || minutes < 5 || minutes > 1440) {
          comparisonSay('请选择至少两个有效配置，填写提示词，并将间隔设置为 5～1440 的整数分钟。', 'error'); return;
        }
        await mutateComparison('PUT', '', { config_ids, prompt: text, interval_minutes: minutes, enabled: comparison.data?.config?.enabled === true }, '同题设置已保存。');
      });
      comparison.controls = { choices, count, prompt, interval, save, run, stop, clear, toggle, toggleLabel, feedback, conflictHint, untestedHint, status, round, fields };
      comparison.painted = null; comparison.dirty = false; comparisonBody.replaceChildren(form); comparisonChoices((config?.config_ids || []).map(id).filter(Boolean));
    }
    function acceptComparison(data, replaceForm) {
      if (!data || !Object.hasOwn(data, 'config') || (data.config !== null && !Array.isArray(data.config?.config_ids)) || (data.round !== null && (!id(data.round?.id) || !['running', 'success', 'partial', 'failed', 'interrupted'].includes(data.round?.status)))) throw new Error('同题对比响应不兼容，请刷新后重试。');
      comparison.data = data; comparison.loaded = true;
      if (replaceForm || !comparison.controls) drawComparison(); else syncComparison();
      renderRows();
      syncControls();
    }
    async function readComparison(revision, replaceForm = false) {
      const data = await request('/gallery/comparison');
      if (!state.destroyed && revision === comparison.revision) acceptComparison(data, replaceForm);
    }
    async function updateMemberDetail() {
      if (state.saved) await readDetail(state.epoch, false);
    }
    async function mutateComparison(method, suffix, body, message) {
      if (comparison.busy || state.busy || !comparison.loaded) return;
      const revision = ++comparison.revision;
      comparison.busy = true; comparisonSay('正在保存同题设置…'); syncControls();
      try {
        await request(`/gallery/comparison${suffix}`, method, body);
        if (state.destroyed || revision !== comparison.revision) return;
        await readComparison(revision, suffix !== '/pause' || !comparison.dirty); await updateMemberDetail();
        comparisonSay(message, 'success'); await refreshGallery();
      } catch (error) { if (!state.destroyed && revision === comparison.revision) comparisonSay(errorText(error), 'error'); }
      finally { if (!state.destroyed && revision === comparison.revision) { comparison.busy = false; syncControls(); if (comparisonRunning()) pollComparison(revision); } }
    }
    async function toggleComparison(enabled) {
      if (!comparison.data?.config || comparison.busy || state.busy) return;
      comparison.pendingEnabled = enabled;
      try {
        if (!enabled) await mutateComparison('POST', '/pause', {}, '同题定时已暂停，当前一轮会继续完成。');
        else if (!comparison.dirty) {
          const config = comparison.data.config;
          await mutateComparison('PUT', '', { config_ids: config.config_ids, prompt: config.prompt, interval_minutes: config.interval_minutes, enabled: true }, '同题定时已开启。');
        }
      } finally { comparison.pendingEnabled = null; syncControls(); }
    }
    async function refreshRoundResults() {
      const logRevision = logs.revision;
      // A catalog loaded mid-round can still show its last participant as generating.
      for (const group of state.groups.filter(group => group.running && member(id(group.config_id)))) {
        if (state.destroyed) return;
        if (state.configID !== id(group.config_id)) await readRun(group);
      }
      await updateMemberDetail();
      if (state.destroyed) return;
      if (logs.revision === logRevision) invalidateLogs();
      await refreshGallery();
    }
    async function stopComparison() {
      const round = comparison.data?.round;
      if (!comparison.loaded || comparison.busy || state.busy || round?.status !== 'running' || !id(round.id)) return;
      if (!confirm(`终止同题对比第 ${round.id} 轮？已完成的作品会保留，排队中的任务不会再开始。已发送到上游的请求仍可能计费。`)) return;
      const revision = ++comparison.revision;
      clearTimeout(comparison.poll); comparison.polls = 0;
      comparison.busy = true; comparisonSay('正在终止本轮…'); syncControls();
      let stopError;
      try {
        try { await request(`/gallery/comparison/rounds/${round.id}/stop`, 'POST', {}); }
        catch (error) { stopError = error; }
        if (state.destroyed) return;
        // Even a rejected or lost reply can mean the old round has ended. Read back once,
        // never retry the stop against whichever round is now current.
        await readComparison(revision, !comparison.dirty);
        if (state.destroyed) return;
        const latest = comparison.data.round;
        if (latest?.id === round.id && latest.status === 'interrupted') comparisonSay('本轮已中断，已完成的作品已保留。', 'success');
        else if (stopError) comparisonSay(errorText(stopError), 'error');
        else comparisonSay(comparisonRunning() ? '当前仍有轮次正在生成，请查看最新进度。' : '本轮已结束，可修改同题设置。');
        if (!comparisonRunning()) await refreshRoundResults();
      } catch (error) {
        if (!state.destroyed) comparisonSay(`未能刷新生成状态：${errorText(error)} 请刷新分组确认。`, 'error');
      } finally {
        if (!state.destroyed) { comparison.busy = false; syncControls(); if (comparisonRunning()) pollComparison(revision); }
      }
    }
    function pollComparison(revision) {
      clearTimeout(comparison.poll);
      comparison.poll = setTimeout(async () => {
        if (state.destroyed || !container.isConnected || revision !== comparison.revision) return;
        try {
          await readComparison(revision);
          if (state.destroyed || revision !== comparison.revision) return;
          if (comparisonRunning()) {
            const maximumSeconds = Math.max(1, comparison.data?.config?.config_ids?.length || comparison.data?.round?.items?.length || 1) * 930;
            if (comparison.polls++ < Math.ceil(maximumSeconds / 2)) pollComparison(revision);
            else comparisonSay('本轮仍在生成，可刷新分组继续查看进度。');
          } else {
            const status = comparison.data?.round?.status;
            comparisonSay(status === 'interrupted' ? '本轮已中断，已完成的作品已保留。' : '本轮同题对比已结束，可在下方查看各配置的作品。', status === 'failed' ? 'error' : status === 'success' ? 'success' : '');
            await refreshRoundResults();
          }
        } catch (error) { if (!state.destroyed && revision === comparison.revision) comparisonSay(errorText(error), 'error'); }
      }, 2000);
    }
    async function runComparison() {
      const config = comparison.data?.config;
      if (comparison.busy || state.busy || !config || comparison.dirty || slotBusy() || conflictIDs(config).length > 0 || untestedIDs(config).length > 0 || !(config.config_ids || []).every(value => comparisonEligible(id(value)))) return;
      const revision = ++comparison.revision; comparison.polls = 0; comparison.busy = true; comparisonSay('正在提交同题生成任务…'); syncControls();
      try {
        await request('/gallery/comparison/run', 'POST', {});
        if (state.destroyed || revision !== comparison.revision) return;
        await readComparison(revision); comparisonSay('本轮已提交，各配置将使用同一条提示词生成。', 'success'); pollComparison(revision);
      } catch (error) { if (!state.destroyed && revision === comparison.revision) comparisonSay(errorText(error), 'error'); }
      finally { if (!state.destroyed && revision === comparison.revision) { comparison.busy = false; syncControls(); } }
    }
    drawComparison();
    async function refreshGallery() {
      await state.viewer?.refresh?.();
    }
    function defaultGroup(groupID) {
      const key = liveKeys(groupID)[0];
      const official = state.optionsGroups.find(group => id(group.id) === groupID);
      return { group_id: groupID, name: official?.name || key?.group_name || `分组 #${groupID}`, model: '', key_id: id(key?.id),
        api_format: 'chat', reasoning_effort: 'default', interval_minutes: 30, timeout_seconds: null, max_output_tokens: null, enabled: false };
    }
    function populateKeys(control, selected) {
      control.replaceChildren(...liveKeys().map(option => el('option', { value: id(option.id) }, `${option.name || 'API Key'} · #${id(option.id)}`)));
      if (!liveKey(selected) && id(selected)) control.prepend(el('option', { value: id(selected), disabled: true }, `原 Key #${id(selected)}（当前不可用）`));
      if (id(selected)) control.value = String(id(selected));
      if (!control.options.length) control.append(el('option', { value: '', disabled: true }, '暂无可用的分组 Key'));
    }
    function drawConfiguration(group, saved) {
      state.controls = null; state.saved = saved ? group : null; state.dirty = false;
      const name = input('gallery_name', group.name || '', { required: true, maxlength: 100 });
      // The model is picked from what the gateway really lists for this group and Key. The saved
      // name is kept whatever the list says: unlisted names become an explicit custom value.
      const model = el('select', { class: 'input', name: 'gallery_model', required: true, 'aria-label': '模型' });
      const custom = input('gallery_model_custom', '', { required: true, maxlength: 150, placeholder: '输入模型名称', 'aria-label': '自定义模型名称', hidden: true });
      const modelHint = el('small', { class: 'helper-gallery-admin-model-hint', role: 'status' });
      const key = el('select', { class: 'input', name: 'gallery_key_id', required: true });
      populateKeys(key, group.key_id);
      const keyHint = el('small', { class: 'helper-gallery-admin-key-hint' });
      const format = el('select', { class: 'input', name: 'gallery_api_format' }, el('option', { value: 'chat' }, 'Chat Completions'), el('option', { value: 'responses' }, 'Responses'));
      format.value = group.api_format === 'responses' ? 'responses' : 'chat';
      // A saved legacy ``none`` is offered and submitted as the default it now runs as. The
      // options are rebuilt by paintEfforts(), which always restores the choice made here or since.
      const effort = el('select', { class: 'input', name: 'gallery_reasoning_effort', 'aria-label': '思考强度' }, EFFORTS.map(value => el('option', { value }, value === 'default' ? DEFAULT_EFFORT : value)));
      effort.value = selectableEffort(group.reasoning_effort);
      const effortHint = el('small', { class: 'helper-gallery-admin-model-hint', role: 'status' });
      const interval = input('gallery_interval_minutes', group.interval_minutes ?? 30, { type: 'number', min: 5, max: 1440, step: 1, required: true });
      const timeout = input('gallery_timeout_seconds', group.timeout_seconds ?? '', { type: 'number', min: 30, max: 900, step: 1, placeholder: `默认 ${state.defaultTimeout} 秒` });
      // Shown as the server reports it: a migrated setup carries the budget it was created with, a
      // new one nothing. Empty is sent as ``null``; nothing is filled in on the administrator's behalf.
      const budget = input('gallery_max_output_tokens', group.max_output_tokens ?? '', { type: 'number', min: 1, max: MAX_OUTPUT_TOKENS, step: 1, placeholder: BUDGET_UNSPECIFIED });
      // A saved setup whose budget the response did not state validly is not decided here. Until the
      // administrator touches the field, a save leaves the stored budget alone and a test waits. A new
      // setup has none yet: its empty field is its own decision.
      const budgetUnconfirmed = saved === true && !budgetAllowed(group.max_output_tokens);
      const save = el('button', { type: 'submit', class: 'button primary' }, icon('checkCircle'), el('span', {}, '保存配置'));
      const cancel = button('取消', () => closeEditor(), 'button ghost');
      const run = button('生成一轮', () => runRow(state.saved), 'button', 'play');
      // Tests the values on screen, so it is offered for an unsaved draft and for an untested
      // setup alike. It never saves, never switches a timer and never publishes a work.
      const test = button('测试生成', () => openTest(testDraft()), 'button', 'sparkles');
      const testNote = el('p', { class: 'caption helper-gallery-admin-test-note', role: 'status' });
      const toggle = input('gallery_enabled', '', { type: 'checkbox', checked: saved && group.enabled === true });
      toggle.className = '';
      const toggleLabel = el('span');
      toggle.addEventListener('change', () => toggleSchedule(toggle.checked));
      const status = el('div', { class: 'helper-gallery-admin-status', role: 'status' });
      const lastError = el('p', { class: 'helper-gallery-admin-error', role: 'status' });
      const conflictNote = el('p', { class: 'caption helper-gallery-admin-conflict', role: 'status' });
      const intervalField = field('生成间隔（分钟）', interval, '默认 30 分钟，可设置 5～1440 分钟。');
      const scheduleNote = el('p', { class: 'caption' }, '智商检测菜单上线后才执行定时生成。');
      const switchControl = toggleControl(toggle, toggleLabel), costNote = el('p', { class: 'caption' });
      const fieldset = el('fieldset', { class: 'helper-gallery-admin-fields' },
        el('div', { class: 'helper-gallery-admin-grid' }, field('展示名称', name),
          el('div', { class: 'field' }, el('span', {}, '模型'), model, custom, modelHint), field('调用 API Key', key),
          field('接口格式', format),
          el('div', { class: 'field' }, el('span', {}, '思考强度'), effort, effortHint),
          field('最大输出 Token', budget, `1～${MAX_OUTPUT_TOKENS} 的整数。留空则不传该参数，由网关或模型决定上限（并非无限制）。作品在长度上限处被截断时可调高；上限较高可能多花额度，网关或模型也可能限制得更低。保存后对新的生成生效，同题对比沿用此设置。`),
          field('生成超时（秒）', timeout, `30～900 秒（最长 15 分钟）；留空使用服务端默认 ${state.defaultTimeout} 秒。同题对比沿用此设置；仅对保存后的新任务生效，超时不自动重试。上游可能有更短时限。`), intervalField), keyHint,
        el('div', { class: 'helper-gallery-admin-actions' }, el('div', { class: 'button-group' }, save, cancel, run, test), switchControl), testNote, scheduleNote, costNote);
      const form = el('form', { class: 'helper-gallery-admin-form' }, status, lastError, conflictNote, fieldset);
      const changed = event => {
        if (event.target === toggle) return;
        // Typing a budget, or clearing it, is the administrator's decision about one that was not reported.
        if (event.target === budget && state.controls?.budgetUnconfirmed) state.controls.budgetUnconfirmed = false;
        state.dirty = true; syncControls();
      };
      form.addEventListener('input', changed); form.addEventListener('change', changed);
      model.addEventListener('change', () => {
        const controls = state.controls; if (!controls) return;
        // Choosing the custom field is a deliberate decision: it outranks a list that happens
        // to name the value prefilled into it, so the name can be edited from there.
        if (model.value === CUSTOM_MODEL) { controls.customMode = controls.customPinned = true; paintModels(); custom.focus(); }
        else if (controls.customMode || controls.customPinned) { controls.customMode = controls.customPinned = false; paintModels(); }
        paintEfforts();
      });
      key.addEventListener('change', () => loadModels());
      form.addEventListener('submit', async event => {
        event.preventDefault();
        if (state.busy || comparison.busy || !liveKey(key.value)) return;
        if (state.adding && state.catalogError) { say('暂时无法确认已有配置，请刷新后再新增分组。', 'error'); return; }
        if (state.adding && !canAdd(state.groupID)) return;
        // The call's setup is read exactly as a test of this same form reads it.
        const setup = formSetup(state.controls);
        // A saved budget the response did not state is not sent while the field is untouched, so the
        // server keeps the stored one. It is not replaced by an empty field on the administrator's behalf.
        if (state.controls.budgetUnconfirmed) delete setup.max_output_tokens;
        const payload = { name: name.value.trim(), ...setup, interval_minutes: Number(interval.value), enabled: state.saved?.enabled === true };
        if (!payload.name || !payload.model || !Number.isInteger(payload.interval_minutes) || payload.interval_minutes < 5 || payload.interval_minutes > 1440) {
          say('请填写名称、模型，并将间隔设置为 5～1440 的整数分钟。', 'error'); return;
        }
        if (payload.timeout_seconds !== null && (!Number.isInteger(payload.timeout_seconds) || payload.timeout_seconds < 30 || payload.timeout_seconds > 900)) {
          say('生成超时应为 30～900 的整数秒，或留空使用服务端默认值。', 'error'); return;
        }
        // The browser already stops an unfinished or out-of-range budget from being submitted. This
        // holds the same line whatever way the form is sent. Only a budget a response did not state
        // is left out above; a value that cannot be sent is refused by its presence, not dropped.
        if (Object.hasOwn(payload, 'max_output_tokens') && !budgetAllowed(payload.max_output_tokens)) { say(BUDGET_INVALID, 'error'); return; }
        const bytes = new TextEncoder();
        if (bytes.encode(payload.name).length > 120 || bytes.encode(payload.model).length > 150) {
          say('名称或模型名称过长，请缩短后保存。', 'error'); return;
        }
        if (await mutate(state.adding ? 'POST' : 'PUT', '', state.adding ? { ...payload, group_id: state.groupID } : payload, '配置已保存。')) { closeEditor(true); say('配置已保存。', 'success'); }
      });
      state.controls = { fieldset, name, model, custom, modelHint, key, format, effort, effortHint, interval, timeout, budget, budgetUnconfirmed, save, run, test, testNote, toggle, toggleLabel, status, lastError, conflictNote, keyHint,
        intervalField, scheduleNote, switch: switchControl, costNote, models: null, modelLoading: false, customMode: false, customPinned: false, seed: group.model || '' };
      paintModels(); paintEfforts();
      configuration.replaceChildren(form); syncControls(); loadModels();
    }
    // Only names the gateway or the catalog can vouch for the shape of are kept; a level outside
    // the server's vocabulary is still shown in the hint, never offered as a choice.
    function normalizeModels(value) {
      const seen = new Set(), models = [];
      for (const entry of Array.isArray(value) ? value : []) {
        const name = typeof entry?.name === 'string' ? entry.name.trim() : '';
        if (!name || name.length > 150 || name === CUSTOM_MODEL || seen.has(name)) continue;
        seen.add(name);
        models.push({ name,
          efforts: Array.isArray(entry.efforts) ? [...new Set(entry.efforts.filter(level => typeof level === 'string' && level))].slice(0, 24) : null,
          default: typeof entry.default === 'string' && entry.default ? entry.default : null,
          source: ['gateway', 'catalog'].includes(entry.source) ? entry.source : null });
      }
      return models;
    }
    async function loadModels() {
      const controls = state.controls, groupID = state.groupID, keyID = id(controls?.key.value);
      const sequence = ++modelRead;
      if (!controls) return;
      controls.modelLoading = false;
      const unavailable = text => { controls.models = null; paintModels(); paintEfforts(); controls.modelHint.replaceChildren(text); };
      if (!groupID || !liveKey(keyID, groupID)) {
        // Without a usable Key of this group the gateway lists nothing. The saved name stays.
        unavailable(state.keyError ? 'API Key 目录暂不可用，暂时无法读取模型清单；可直接填写模型名称。' : '此分组尚无可用的 Key，暂时无法读取模型清单。');
        return;
      }
      const cacheKey = `${groupID}:${keyID}`;
      controls.models = null; controls.modelLoading = true; paintModels(); paintEfforts();
      controls.modelHint.replaceChildren('正在读取模型清单…');
      try {
        let entry = modelCache.get(cacheKey);
        if (!entry || Date.now() - entry.at > MODEL_LIST_TTL) {
          const data = await request(`/gallery/groups/${groupID}/models?key_id=${keyID}`);
          if (!data || !Array.isArray(data.models)) throw new Error('模型清单响应不兼容，请刷新后重试。');
          entry = { at: Date.now(), models: normalizeModels(data.models) };
          modelCache.set(cacheKey, entry);
        }
        // Another Key, group or form may have been chosen while this read was out. Only the read
        // that is still current may paint, and it paints the selection of this moment.
        if (state.destroyed || sequence !== modelRead || state.controls !== controls) return;
        controls.models = entry.models; controls.modelLoading = false; paintModels(); paintEfforts();
        const kept = modelValue(controls).trim();
        controls.modelHint.replaceChildren(!entry.models.length ? '未读取到模型清单，可直接填写模型名称。'
          : kept && controls.customMode ? `模型 ${kept} 不在该 Key 的清单中，已按原样保留。` : '');
      } catch (error) {
        if (state.destroyed || sequence !== modelRead || state.controls !== controls) return;
        controls.modelLoading = false;
        // Nothing is selected on the administrator's behalf: the list stays empty, the name stays.
        unavailable(`模型清单读取失败：${errorText(error)} `);
        const retry = button('重试', () => loadModels(), 'button link'); retry.disabled = false;
        controls.modelHint.append(retry);
      }
    }
    function paintModels() {
      const controls = state.controls; if (!controls) return;
      const models = controls.models, names = (models || []).map(entry => entry.name);
      // The value of this moment, including a name typed while the list was still loading. The
      // seed is the saved name, used once by the first paint; afterwards the controls are the truth.
      const current = controls.customMode ? controls.custom.value : (controls.model.value || controls.seed);
      controls.seed = '';
      // A loaded list that does not name the current model never swaps it for a listed one. An
      // empty custom value is a deliberate choice too, so it is not switched back to the list.
      if (models && current && !controls.customPinned) controls.customMode = !names.includes(current);
      const value = controls.customMode ? controls.custom.value : current;
      controls.model.replaceChildren(
        el('option', { value: '' }, models ? (names.length ? '选择模型' : '未读取到模型') : '选择模型'),
        ...names.map(name => el('option', { value: name }, name)),
        ...(!controls.customMode && value && !names.includes(value) ? [el('option', { value: value }, value)] : []),
        el('option', { value: CUSTOM_MODEL }, '自定义模型…'));
      controls.model.value = controls.customMode ? CUSTOM_MODEL : value || '';
      if (!controls.customMode) controls.custom.value = value || '';
      // A hidden custom field must not take part in validation, or a listed model could not be saved.
      controls.custom.hidden = controls.custom.disabled = !controls.customMode;
    }
    function paintEfforts() {
      const controls = state.controls; if (!controls) return;
      const entry = controls.models?.find(item => item.name === modelValue(controls).trim());
      const levels = entry?.efforts ?? null, selected = selectableEffort(controls.effort.value);
      // Every level stays where it is and stays selectable. The ones the model lists are marked
      // in place; the saved choice is kept whatever the list says, and is never moved to a
      // listed level or to the model's default.
      controls.effort.replaceChildren(...EFFORTS.map(value => el('option', { value },
        value === 'default' ? DEFAULT_EFFORT : levels?.includes(value) ? `${value}（${effortSource(entry.source)}）` : value)));
      controls.effort.value = selected;
      const parts = ['不传参数时不发送额外参数；其他档位按原样发送，可能被模型或网关映射或忽略。'];
      if (entry) {
        parts.push(levels ? `模型档位（${effortSource(entry.source)}）：${levels.join('、') || '无'}${entry.default ? ` · 模型默认档位 ${entry.default}` : ''}` : '未读取到该模型的档位信息。');
        if (levels && selected !== 'default' && !levels.includes(selected)) parts.push(`当前选择 ${selected} 不在上述档位中，已按原样保留。`);
      }
      controls.effortHint.textContent = parts.join(' ');
    }
    async function readDetail(epoch, replaceForm = false) {
      const groupID = state.groupID;
      const configID = state.configID;
      if (!configID) return null;
      const sequence = nextRead(detailReads, configID);
      const detail = await request(configPath(configID));
      if (!current(epoch) || !readIsCurrent(detailReads, configID, sequence)) return null;
      const group = detailGroup(detail);
      if (!group || id(group.config_id) !== configID || id(group.group_id) !== groupID) throw new Error('模型配置响应不兼容，请刷新后重试。');
      state.saved = group; state.detail = detail; updateCatalogGroup(group);
      if (replaceForm) drawConfiguration(group, true); else syncControls();
      followRun(group);
      return detail;
    }
    async function mutate(method, suffix, body, success) {
      if (state.busy || comparison.busy || !state.groupID) return;
      const epoch = state.epoch, groupID = state.groupID;
      state.busy = true; say('正在保存…'); syncControls();
      try {
        const creating = state.adding;
        const detail = await request(creating ? '/gallery/configs' : `${configPath(state.configID)}${suffix}`, method, body);
        if (!current(epoch)) return;
        const group = detailGroup(detail), configID = id(group?.config_id);
        if (!configID || id(group.group_id) !== groupID || (!creating && configID !== state.configID)) throw new Error('模型配置响应不兼容，请刷新后重试。');
        supersedeReads(configID);
        state.configID = configID; state.adding = false; state.detail = detail; state.saved = group;
        updateCatalogGroup(group);
        if (!suffix || !state.dirty) drawConfiguration(group, true);
        followRun(group, true);
        comparisonChoices();
        // The success message is shown once every row's conflict answer is current, right before
        // the editor closes, so it never lingers beside an older copy of itself.
        await refreshConflicts();
        say(success, 'success');
        await refreshGallery();
        return true;
      } catch (error) { if (current(epoch)) say(errorText(error), 'error'); return false; }
      finally { if (current(epoch)) { state.busy = false; syncControls(); } }
    }
    async function toggleSchedule(enabled) {
      if (state.busy || comparison.busy || !state.saved || comparisonMember()) return;
      state.pendingEnabled = enabled;
      try {
        if (!enabled) await mutate('POST', '/pause', {}, '自动生成已暂停。');
        else if (!state.dirty && liveKey(state.saved.key_id)) await mutate('PUT', '', { ...configPayload(state.saved), enabled: true }, '自动生成已开启。');
      } finally { state.pendingEnabled = null; syncControls(); }
    }
    async function readRun(config) {
      const configID = id(config.config_id), sequence = nextRead(runReads, configID), detail = await request(configPath(configID));
      if (state.destroyed || !findConfig(configID) || !readIsCurrent(runReads, configID, sequence)) return null;
      const group = detailGroup(detail);
      if (!group || id(group.config_id) !== configID || id(group.group_id) !== id(config.group_id)) throw new Error('生成状态响应不兼容，请刷新后重试。');
      updateCatalogGroup(group);
      if (state.configID === configID) { state.saved = group; state.detail = detail; }
      syncControls(); followRun(group); return group;
    }
    function pollGeneration(config) {
      clearTimeout(state.poll);
      state.pollConfig = id(config.config_id);
      state.poll = setTimeout(async () => {
        state.poll = null;
        if (state.destroyed || !container.isConnected) { state.pollConfig = null; return; }
        if (state.busy || comparison.busy) { pollGeneration(config); return; }
        try {
          const group = await readRun(config);
          if (!group) return;
          if (group.running) {
            if (state.polls++ < 465) pollGeneration(group);
            else say('本轮仍在生成，可点击刷新分组继续查看进度。');
          } else { say(group.last_error ? `生成失败：${String(group.last_error)}` : '本轮生成已结束，可在下方查看作品。', group.last_error ? 'error' : 'success'); await refreshGallery(); }
        } catch (error) { if (!state.destroyed) say(`${errorText(error)} 可点击刷新分组查看执行结果。`, 'error'); }
        finally { if (!state.poll) state.pollConfig = null; }
      }, 2000);
    }
    async function runRow(config) {
      const configID = id(config?.config_id);
      if (state.busy || comparison.busy || !canRun(configID)) return;
      state.busy = true; say('正在提交生成任务…'); syncControls();
      try {
        await request(`${configPath(configID)}/run`, 'POST', {});
        if (state.destroyed) return;
        updateCatalogGroup({ ...config, running: true });
        say('任务已提交，正在等待生成结果…', 'success');
        stopPolling(); pollGeneration(config); await readRun(config);
      } catch (error) { if (!state.destroyed) say(errorText(error), 'error'); }
      finally { if (!state.destroyed) { state.busy = false; syncControls(); } }
    }
    // The management preview's work modal hands over a configuration ID. What gets tested is the
    // configuration as saved now, never the historical work that modal is displaying.
    function testFromWork(source) {
      const config = findConfig(id(source?.config_id));
      if (state.destroyed) return;
      if (!config) { say('该配置已不在列表中，请刷新分组后再测试。', 'error'); return; }
      openTest(config);
    }
    // One administration entry for a test. The form passes its draft, a row or the work modal the
    // saved configuration. The dialog states what will be called, sends the paid request only
    // after a confirmation and only once, and shows the reply in a sandboxed frame.
    function openTest(source) {
      if (state.destroyed) return;
      if (state.test) closeTest(true);
      const groupID = id(source?.group_id), keyID = id(source?.key_id), timeout = source?.timeout_seconds, budget = source?.max_output_tokens;
      // A row hands over the setup as saved now. Its budget is sent only as the server states it: the
      // number, or ``null`` when the gateway decides. One this page may not send, or none at all, is
      // never replaced by an empty one: the paid request then waits for a fresh read or a correction
      // instead of running without the limit.
      const budgetKnown = budgetAllowed(budget);
      const draft = { config_id: id(source?.config_id), group_id: groupID, model: String(source?.model ?? '').trim(), key_id: keyID,
        api_format: source?.api_format === 'responses' ? 'responses' : 'chat', reasoning_effort: selectableEffort(source?.reasoning_effort),
        timeout_seconds: Number.isInteger(timeout) && timeout >= 30 && timeout <= 900 ? timeout : null, max_output_tokens: budgetKnown ? budget : undefined };
      const keyName = liveKeys(groupID).find(item => id(item.id) === keyID)?.name || `Key #${keyID}`;
      const official = state.optionsGroups.find(group => id(group.id) === groupID);
      const reason = !draft.model ? '尚未选择模型。' : !groupID ? '尚未选择分组。' : !liveKey(keyID, groupID) ? '该 Key 当前不可用，请更换后再测试。' : !budgetKnown ? BUDGET_UNKNOWN : '';
      const status = el('div', { class: 'helper-gallery-admin-status', role: 'status', 'aria-live': 'polite' });
      const output = el('div', { class: 'helper-gallery-test-output' });
      const start = el('button', { type: 'button', class: 'button primary' }, icon('sparkles'), el('span', {}, '开始测试'));
      start.addEventListener('click', startTest);
      const close = button('关闭', () => closeTest(), 'button ghost');
      const dialog = el('dialog', { class: 'modal-content helper-gallery-dialog helper-gallery-test', 'aria-label': '测试生成' },
        el('div', { class: 'modal-header' }, el('h3', { class: 'modal-title' }, '测试生成'), close),
        el('div', { class: 'modal-body helper-gallery-dialog-body' },
          el('p', { class: 'caption helper-gallery-test-note' }, '按下列设置实际调用一次模型，消耗该分组 Key 的额度。结果只在此处展示，不进入作品列表，也不会自动重试。'),
          el('dl', { class: 'detail-grid helper-gallery-test-facts' }, [
            ['分组', !groupID ? '未选择' : official?.name || `分组 #${groupID}`], ['模型', draft.model || '未选择'], ['API Key', keyName],
            ['接口格式', draft.api_format === 'responses' ? 'Responses' : 'Chat Completions'], ['思考强度', effortLabel(draft.reasoning_effort)],
            ['最大输出 Token', !budgetKnown ? '无法确认' : draft.max_output_tokens === null ? BUDGET_UNSPECIFIED : `${draft.max_output_tokens} Token`],
            ['生成超时', draft.timeout_seconds ? `${draft.timeout_seconds} 秒` : `服务端默认 ${state.defaultTimeout} 秒`],
          ].map(([label, value]) => el('div', { class: 'detail-item' }, el('dt', {}, label), el('dd', {}, value)))),
          status, output),
        el('div', { class: 'modal-footer' }, start));
      // Escape follows the same rule as the close button: a running test asks before its result
      // is dropped, and a request being submitted cannot be abandoned at all.
      dialog.addEventListener('cancel', event => { event.preventDefault(); closeTest(); });
      state.test = { dialog, draft, keyName, reason, start, close, status, output, phase: 'ready', id: null, started: 0, reads: 0, failures: 0, result: null, message: '', kind: '' };
      document.body.append(dialog); dialog.showModal(); paintTest(); syncControls();
    }
    function closeTest(force = false) {
      const test = state.test; if (!test) return true;
      const live = testLive();
      if (!force && live && (test.phase === 'submitting' || !confirm('测试仍在进行，关闭后本页不再显示结果。已发出的请求仍会计费，任务不会取消，也不会自动重试。确定关闭？'))) return false;
      clearTimeout(state.testPoll); state.test = null;
      if (test.dialog.open) test.dialog.close();
      test.dialog.remove();
      if (!state.destroyed) {
        // A test still running keeps the slot taken until a catalog read says otherwise.
        if (live) { state.testing = true; state.testPolls = 0; followTest(); }
        syncControls();
      }
      return true;
    }
    function paintTest(message = state.test?.message ?? '', kind = state.test?.kind ?? '') {
      const test = state.test; if (!test) return;
      Object.assign(test, { message, kind });
      const { phase, draft } = test;
      test.close.disabled = phase === 'submitting';
      test.start.disabled = phase !== 'ready' || !!test.reason || slotBusy();
      test.output.replaceChildren();
      const line = (text, error = false) => { test.status.className = `helper-gallery-admin-feedback ${error ? 'error' : ''}`; test.status.textContent = text; };
      if (phase === 'ready') line([message, test.reason, generationActive() ? '有作品正在生成，结束后可以测试。' : state.testing ? '另一处正在测试生成，结束后可以测试。' : ''].filter(Boolean).join(' '), kind === 'error');
      else if (phase === 'submitting') line('正在提交测试任务…');
      // A failed status read is said here while the wait goes on; the paid request is not repeated.
      else if (phase === 'running') line(`${message ? `${message} ` : ''}正在生成，已等待 ${Math.max(0, Math.round((Date.now() - test.started) / 1000))} 秒；超时上限 ${draft.timeout_seconds ?? state.defaultTimeout} 秒。关闭对话框不会取消任务。`);
      else if (phase === 'lost') line(`未能读到测试结果：${test.error} 任务不会被重发；可关闭后点击「刷新分组」确认状态。`, true);
      else testResult(test);
    }
    async function startTest() {
      const test = state.test;
      if (!test || test.phase !== 'ready' || test.reason || state.busy || comparison.busy) return;
      const { draft, keyName } = test;
      // The confirmation names what is really called, so nobody mistakes this for replaying a work.
      if (!confirm(`测试生成将调用模型 ${draft.model}（Key：${keyName}，思考强度 ${effortLabel(draft.reasoning_effort)}，最大输出 Token ${draft.max_output_tokens === null ? '由网关决定' : draft.max_output_tokens}），实际消耗该分组 Key 的额度。结果不会进入作品列表。继续？`)) return;
      // A second click that queued behind the confirmation finds the phase already moved on.
      if (state.test !== test || test.phase !== 'ready' || testLive()) return;
      test.phase = 'submitting'; paintTest(); syncControls();
      try {
        const { group_id, model, key_id, api_format, reasoning_effort, timeout_seconds, max_output_tokens } = draft;
        const reply = await request('/gallery/test', 'POST', { group_id, model, key_id, api_format, reasoning_effort, timeout_seconds, max_output_tokens });
        if (state.destroyed || state.test !== test) return;
        const token = testID(reply?.id);
        if (!token) throw new Error('测试任务响应不兼容，请刷新后重试。');
        test.id = token; test.phase = 'running'; test.started = Date.now();
        paintTest(); pollTest();
      } catch (error) {
        if (state.destroyed || state.test !== test) return;
        // Nothing was accepted, so nothing is retried behind the administrator's back.
        test.phase = 'ready'; paintTest(errorText(error), 'error'); syncControls();
      }
    }
    function pollTest() {
      const test = state.test;
      if (!test || test.phase !== 'running') return;
      clearTimeout(state.testPoll);
      state.testPoll = setTimeout(async () => {
        state.testPoll = null;
        if (state.destroyed || state.test !== test || test.phase !== 'running') return;
        const giveUp = error => { test.phase = 'lost'; test.error = error; paintTest(); syncControls(); state.testing = true; state.testPolls = 0; followTest(); };
        try {
          const result = await request(`/gallery/test/${test.id}`);
          if (state.destroyed || state.test !== test) return;
          if (!result || !['running', 'success', 'failed'].includes(result.status)) throw new Error('测试结果响应不兼容。');
          test.failures = 0;
          if (result.status === 'running') {
            // Bounded like the other polls: past the timeout only a catalog read answers.
            if (test.reads++ < Math.ceil(((test.draft.timeout_seconds ?? state.defaultTimeout) + 90) / 2)) { paintTest(); pollTest(); }
            else giveUp('等待已超过超时上限。');
            return;
          }
          test.phase = 'done'; test.result = result; paintTest(); syncControls();
          await settleTest();
        } catch (error) {
          if (state.destroyed || state.test !== test) return;
          // Only the status read is repeated, never the paid request.
          if (++test.failures < 6) { paintTest(`状态读取失败，正在重试：${errorText(error)}`); pollTest(); }
          else giveUp(errorText(error));
        }
      }, 2000);
    }
    async function settleTest() {
      // Only the server's answer about the setups changes here. The form on screen is not
      // redrawn: an unsaved draft must survive its own test.
      await refreshConflicts();
      if (!state.destroyed && state.configID && state.saved) { try { await readDetail(state.epoch, false); } catch (_) { /* the next read shows it */ } }
    }
    function testResult(test) {
      const result = test.result, draft = test.draft, success = result.status === 'success', summary = result.summary;
      const format = draft.api_format === 'responses' ? 'Responses' : 'Chat Completions', effort = effortLabel(result.reasoning_effort ?? draft.reasoning_effort);
      const pills = el('div', { class: 'helper-gallery-admin-status' });
      // That the call succeeded and that the reply is a displayable work are two separate facts:
      // plain text is a successful reply that does not qualify.
      pills.append(el('span', { class: `pill ${success ? 'green' : 'red'}` }, success ? '生成成功' : '生成失败'));
      if (success) pills.append(el('span', { class: `pill ${result.qualified === true ? 'green' : 'amber'}` }, result.qualified === true ? '测试通过' : '未通过作品测试'));
      const nodes = [pills, el('p', { class: 'caption helper-gallery-test-meta' }, `模型 ${result.model || draft.model} · 思考强度 ${effort} · 本次请求接口 ${format} · 耗时 ${result.latency_ms == null ? '—' : `${result.latency_ms}ms`}`)];
      if (success) {
        // The pass covers exactly the settings above. It says nothing about any other prompt.
        nodes.push(el('p', { class: 'caption' }, result.qualified === true ? '通过只表示以上设置能生成可展示的作品，不保证其他提示词的结果。' : '结果不是可展示的 HTML、SVG 或图片作品，不计为通过。'));
        const content = typeof result.content === 'string' ? result.content : '';
        nodes.push(el('div', { class: 'helper-gallery-large helper-gallery-test-preview' }, content && typeof window.helperGalleryArtwork === 'function'
          ? window.helperGalleryArtwork({ kind: result.kind, content, mime: result.mime, status: 'success', title: '测试生成作品' }, true)
          : el('div', { class: 'helper-gallery-placeholder' }, content ? '预览不可用' : '没有返回可展示的内容')));
      } else {
        const text = [`结果：失败${summary?.status != null ? ` · HTTP ${summary.status}` : ''}${['type', 'code', 'request_id'].map(key => summary?.[key] ? ` · ${key}=${summary[key]}` : '').join('')}`,
          `原因：${result.error || '—'}`, `摘要：${summary?.message || '—'}`, ...(result.diagnostic ? [`诊断：${result.diagnostic}`] : []), ...(effortAdvice(result) ? [effortAdvice(result)] : [])].join('\n');
        nodes.push(el('p', { class: 'helper-gallery-admin-error helper-gallery-test-diagnostic' }, text));
        nodes.push(button('复制诊断', async () => {
          const copied = await copyLogText(`测试生成 · 模型 ${result.model || draft.model} · 思考强度 ${effort}\n${text}`);
          if (state.test === test && test.phase === 'done') { test.status.textContent = copied ? '已复制诊断。' : '复制失败，请手动选择文本复制。'; test.status.className = `helper-gallery-admin-feedback ${copied ? 'success' : 'error'}`; }
        }, 'button small ghost', 'clipboard'));
      }
      if (result.prompt) nodes.push(el('h4', {}, '生成提示词'), el('pre', { class: 'helper-gallery-prompt' }, String(result.prompt)));
      test.status.className = ''; test.status.textContent = '';
      test.output.replaceChildren(...nodes);
    }
    function chooseGroup() {
      if (!state.adding || state.busy || comparison.busy) return;
      const groupID = id(select.value), previous = state.groupID;
      if (state.dirty && !confirm('放弃此配置尚未保存的修改？')) { select.value = previous || ''; return; }
      state.epoch++; state.groupID = groupID; state.saved = null; state.detail = null; state.dirty = false; state.controls = null; modelRead++;
      editorFeedback.textContent = '';
      if (!groupID) { configuration.replaceChildren(el('p', { class: 'caption' }, '选择一个上游分组后设置模型。')); return; }
      drawConfiguration(defaultGroup(groupID), false);
    }
    select.addEventListener('change', chooseGroup);
    async function loadCatalog() {
      if (state.busy || comparison.busy || state.destroyed) return;
      const revision = ++comparison.revision; clearTimeout(comparison.poll);
      state.busy = true; syncControls();
      const results = await Promise.allSettled([request('/gallery'), request('/gallery/options'), request('/gallery/comparison')]);
      if (state.destroyed) return;
      const [catalog, options, shared] = results;
      if (catalog.status === 'fulfilled' && Array.isArray(catalog.value?.groups)) {
        const previouslyRunning = new Set(state.groups.filter(g => g.running).map(g => id(g.config_id)));
        state.groups = catalog.value.groups.filter(group => id(group?.config_id) && id(group?.group_id));
        syncLogConfigs(state.groups.some(g => previouslyRunning.has(id(g.config_id)) && !g.running));
        state.catalogLoaded = true; state.catalogError = null;
        state.timezone = typeof catalog.value.timezone === 'string' ? catalog.value.timezone : 'Asia/Shanghai';
        const defaultTimeout = catalog.value.default_timeout_seconds;
        if (Number.isInteger(defaultTimeout) && defaultTimeout >= 30 && defaultTimeout <= 900) state.defaultTimeout = defaultTimeout;
        // A refresh also re-reads the model lists; an older server without the field answers false.
        state.testing = catalog.value.testing === true && !testLive();
        modelCache.clear();
        if (!state.editorOpen) feedback.textContent = '';
      } else {
        const message = catalog.status === 'rejected' ? errorText(catalog.reason) : '已保存分组列表响应不兼容。';
        state.catalogError = message;
        feedback.textContent = message; feedback.className = 'helper-gallery-admin-feedback error';
        if (!state.catalogLoaded) { groupCount.textContent = '暂未读取已保存分组'; list.replaceChildren(el('p', { class: 'caption' }, '无法确认已有配置，请刷新后重试。')); }
      }
      if (options.status === 'fulfilled' && options.value && Array.isArray(options.value.groups) && Array.isArray(options.value.keys)) {
        state.optionsLoaded = true;
        state.optionsGroups = options.value.groups.filter(group => id(group?.id));
        state.keys = options.value.keys.filter(key => id(key?.id) && id(key?.group_id));
        state.groupError = options.value.group_error ? String(options.value.group_error) : null;
        state.keyError = options.value.key_error ? String(options.value.key_error) : null;
      } else {
        state.optionsLoaded = false;
        const message = options.status === 'rejected' ? errorText(options.reason) : '分组与 API Key 目录响应不兼容。';
        state.groupError = message; state.keyError = message;
      }
      if (shared.status === 'fulfilled') {
        try { acceptComparison(shared.value, !comparison.dirty); }
        catch (error) { comparison.loaded = false; syncComparison(); comparisonSay(errorText(error), 'error'); }
      } else {
        comparison.loaded = false; syncComparison();
        comparisonSay(`同题设置读取失败：${errorText(shared.reason)} 请刷新分组重试。`, 'error');
      }
      comparisonChoices();
      if (state.editorOpen && state.groupID) {
        if (state.dirty && state.controls) {
          const summary = findConfig(state.configID);
          if (state.saved && summary) state.saved = summary;
          populateKeys(state.controls.key, state.controls.key.value);
          // A Key that only became usable now gets its model list; an open draft is not redrawn.
          if (!state.controls.models && !state.controls.modelLoading) loadModels();
        } else if (state.configID) {
          try { await readDetail(state.epoch, true); } catch (error) { say(errorText(error), 'error'); }
        } else drawConfiguration(defaultGroup(state.groupID), false);
      }
      state.busy = false; renderRows(); syncControls();
      if (comparisonRunning()) pollComparison(revision);
      else {
        const running = state.groups.find(config => config.running);
        if (running) { stopPolling(); pollGeneration(running); }
      }
      followTest();
    }
    loadCatalog().catch(error => { if (!state.destroyed) { state.busy = false; say(errorText(error), 'error'); syncControls(); } });
    return { refresh: loadCatalog, destroy };
  };
})();
