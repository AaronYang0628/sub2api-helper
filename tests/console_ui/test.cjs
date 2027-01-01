/* Offline regression for the embedded console, native sizing and menu readback. */
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');
const { createRequire } = require('node:module');
const { createHash } = require('node:crypto');
const root = path.resolve(__dirname, '../..');
const { chromium } = createRequire(path.join(root, 'ui/package.json'))(process.env.HELPER_PLAYWRIGHT_PATH || 'playwright-core');
(async () => {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'helper-console-ui-'));
  let publicOrigin = 'https://api.example.test', syncedOrigin = publicOrigin;
  let skipAutomatic = false;
  let siteAccent = 'teal', failTheme = false;
  let modules = { benchmark: true, pricing: false, ranking: true, catalog: true, operations: false, guide: false, polls: false, guide_public: false, catalog_prices: true, visibility: { benchmark: 'user', pricing: 'user', ranking: 'user', catalog: 'user', operations: 'admin', guide: 'user', polls: 'user' } };
  let rejectSave = false, rejectSync = false, unverified = false, rejectModules = false, rejectMenuRead = false;
  let legacyMail = true, smtpSaved = false, rejectSmtpSave = false, failSmtpTest = false, noLogin = false;
  const missingSecret = '尚未在 Helper 填写 SMTP 密码';
  // Helper environment settings or a sub2api account without login are ready without a saved secret.
  const mailReady = () => legacyMail || smtpSaved || noLogin;
  const smtpSettings = () => ({ configured: mailReady(), source: legacyMail ? 'legacy' : 'upstream', problem: mailReady() ? null : 'password_missing', problem_text: mailReady() ? null : missingSecret, password_saved: smtpSaved });
  let schedules = [];
  let nativeUI = false;
  const exchangeGroup = { id: 18, group_name: '订阅 A', name: '订阅 A', platform: 'openai', status: 'active', subscription_type: 'subscription', daily_limit_usd: 5, weekly_limit_usd: 20, monthly_limit_usd: 60 };
  const exchangeGroups = [exchangeGroup, { ...exchangeGroup, id: 19, status: 'disabled' }, { ...exchangeGroup, id: 20, subscription_type: 'standard' }];
  let exchangeSettings = { enabled: false, offers: [] };
  const exchangeOrder = { order_id: 'ab1234', user_id: 41, group_id: 18, group_name: '订阅 A', validity_days: 30, price: '12.50', will_reset: false,
    status: 'needs_review', stage: 'deduct_uncertain', created_at: '2026-11-03T11:30:00Z', available_actions: ['retry_grant', 'mark_resolved'] };
  // Realistic audit history, newest first like store.audits(): 25 rows paginate 20 + 5.
  const auditEntries = Array.from({ length: 25 }, (_, index) => ({
    id: 25 - index, at: `2026-11-02T07:${String(59 - index).padStart(2, '0')}:00Z`,
    action: ['schedule.update', 'user.email', 'rule.test_email', 'modules.sync', 'automation.run'][index % 5],
    target: String(100 + index), status: index % 7 === 6 ? 'error' : index === 3 ? 'warning' : 'ok',
    detail: index % 7 === 6 ? 'SMTP 发送失败，请检查配置' : index === 3 ? '发送结果未知，等待人工核对' : `规则 #${1 + (index % 3)} 已按配置执行`,
  }));
  // Soft-archive waterline of the mock store: rows with id <= auditBoundary answer only in the archived view.
  let auditBoundary = 0;
  const auditScoped = archived => auditEntries.filter(entry => archived ? entry.id <= auditBoundary : entry.id > auditBoundary);
  let rules = [{ id: '1', name: '旧闲置提醒规则', days: 30, subject: '账户长期未使用提醒', body: '您好 {username}', disable_after_email: false, enabled: false }];
  rules.push({ ...rules[0], id: '2', name: '启用中的提醒', enabled: true, subject: '提醒 · {username}' });
  const reminderUsers = [
    ...['first', 'second', 'no-email'].map((username, i) => ({ id: i + 1, email: i === 2 ? '' : `${username}@example.test`, username, status: 'active', role: 'user' })),
    { id: 4, email: 'idle@example.test', username: 'idle-user', status: 'active', role: 'user' },
    { id: 5, email: 'manual@example.test', username: 'manual-user', status: 'active', role: 'user' },
    { id: 6, email: 'low@example.test', username: 'low-user', status: 'active', role: 'user' },
    { id: 7, email: 'both@example.test', username: 'both-user', status: 'active', role: 'user' },
  ];
  const reminderAt = '2026-11-02T08:00:00Z';
  const reminderMarks = { 1: { rule_id: 1, rule_name: rules[0].name, at: reminderAt } };
  // Mail marks and balance flags are separate server-side state, merged into each row's summary at
  // read time like store.row_states(): the live balance flag outranks the mail colour, and each of the
  // two clear actions touches only its own half. balanceTtlMs is how far ahead the served expiry sits.
  let balanceTtlMs = 600000, failCombined = false, balanceExpiryAt = null;
  const balanceExpiry = () => balanceExpiryAt || new Date(Date.now() + balanceTtlMs).toISOString();
  const mailState = {
    1: { reminded: true, idle_reminder: null, reminder_test: { rule_id: 1, rule_name: rules[0].name, at: reminderAt }, manual: null, last_at: reminderAt, last_kind: 'reminder_test', count: 1, tone: 'yellow', tone_label: `已发测试提醒（${rules[0].name}）`, tone_at: reminderAt },
    4: { reminded: true, idle_reminder: { rule_id: 1, rule_name: rules[0].name, at: '2026-11-01T10:00:00Z' }, reminder_test: null, manual: null, last_at: '2026-11-01T10:00:00Z', last_kind: 'idle_reminder', count: 1, tone: 'yellow', tone_label: `已发闲置提醒（${rules[0].name}）`, tone_at: '2026-11-01T10:00:00Z' },
    5: { reminded: false, idle_reminder: null, reminder_test: null, manual: { at: '2026-11-02T09:15:00Z', kind: 'manual_console' }, last_at: '2026-11-02T09:15:00Z', last_kind: 'manual_console', count: 1, tone: null, tone_label: '', tone_at: '' },
    7: { reminded: true, idle_reminder: { rule_id: 1, rule_name: rules[0].name, at: '2026-11-01T10:00:00Z' }, reminder_test: null, manual: null, last_at: '2026-11-01T10:00:00Z', last_kind: 'idle_reminder', count: 1, tone: 'yellow', tone_label: `已发闲置提醒（${rules[0].name}）`, tone_at: '2026-11-01T10:00:00Z' },
  };
  const balanceFlags = {
    6: { tone: 'green', balance: '1', spent: '3', flag: 'flag-6-a' },
    7: { tone: 'green', balance: '0.5', spent: '3', flag: 'flag-7-a' },
  };
  const initialMarkState = () => ({ mail: JSON.parse(JSON.stringify(mailState)), balance: JSON.parse(JSON.stringify(balanceFlags)), marks: JSON.parse(JSON.stringify(reminderMarks)) });
  const savedMarkState = initialMarkState();
  function resetMarkState() {
    for (const key of Object.keys(mailState)) delete mailState[key];
    for (const key of Object.keys(balanceFlags)) delete balanceFlags[key];
    for (const key of Object.keys(reminderMarks)) delete reminderMarks[key];
    Object.assign(mailState, savedMarkState.mail); Object.assign(balanceFlags, savedMarkState.balance); Object.assign(reminderMarks, savedMarkState.marks);
  }
  function serveSummaries() {
    const out = {};
    for (const [id, mail] of Object.entries(mailState)) out[id] = { ...mail, source: mail.tone ? 'mail' : '', has_mail: true };
    for (const [id, flag] of Object.entries(balanceFlags)) {
      const base = out[id] || { reminded: false, idle_reminder: null, reminder_test: null, manual: null, last_at: '', last_kind: '', count: 0, has_mail: false };
      out[id] = { ...base, tone: flag.tone, tone_label: `余额 $${flag.balance} 低于今日总消耗（含订阅） $${flag.spent}`, tone_at: '', source: 'balance', balance_expires_at: balanceExpiry(), balance_flag_id: flag.flag };
    }
    return out;
  }
  let nextMailHistoryId = 26;
  const mailHistoryEntries = Array.from({ length: 25 }, (_, index) => {
    const kinds = ['idle_reminder', 'reminder_test', 'manual_console', 'manual_native'];
    const kind = kinds[index % 4];
    return {
      id: 25 - index,
      at: `2026-11-02T06:${String(59 - index).padStart(2, '0')}:00Z`,
      kind,
      user_id: (index % 5) + 1,
      recipient: `user${(index % 5) + 1}@example.test`,
      username: `user-${(index % 5) + 1}`,
      rule_id: kind.startsWith('manual') ? null : 1,
      rule_name: kind.startsWith('manual') ? '' : rules[0].name,
      subject: `测试主题 #${25 - index}`, has_content: index === 0,
      actor_id: kind === 'idle_reminder' ? null : 1,
    };
  });
  let failMailHistory = false, syncModelMode = 'unchanged';
  const previewToken = (userId, ruleId) => `preview-${userId}-${ruleId}`;
  let rejectReminder = false;
  const builtin = { id: 'builtin:maintenance', builtin: true, name: '服务维护通知', subject: '维护通知', body: '您好 {username}', color: 'gray' };
  let emailTemplates = [builtin];
  let automations = [
    { id: '1', name: '旧订阅倍率规则', type: 'subscription_multiplier', timezone: 'Europe/London', enabled: false, group_id: 88, expires_within_days: 2, remaining_fraction_gt: 0.5, quota_period: 'month', multiplier: 0.5, scope: 'user_group', restore_on_exit: false },
    { id: '2', name: '旧月度奖励规则', type: 'monthly_rewards', timezone: 'Europe/London', enabled: false, mode: 'approval', rewards: [{ rank: 1, amount: 50 }, { rank: 2, amount: 30 }, { rank: 3, amount: 10 }] }
  ];
  let delayPreviewMs = 0, limitAutomation = false, holdMetrics = false, failSettlements = false, holdCompatibility = false, failAudit = false, auditGate = null;
  let metricRows = 12, metricCoverage = 'ok';
  let pricingSettings = { cost_items: [], model_prices: {} }, pricingConflict = false;
  const groupSnapshot = { groups: [{ id: 1, name: '按量分组' }, { id: 2, name: '公开备用' }], items: [], allocations: [],
      subscriptions: [{ platform: 'openai', name: 'OpenAI', paid_cny: '300.00', entries: 2 }], start_date: '2026-11-01', end_date: '2026-11-30' };
  const costCategories = [{ id: 'subscription', name: '官方订阅', active: true }, { id: 'servers', name: '服务器', active: true }, { id: 'network', name: '网络', active: true }, { id: 'custom_inactive', name: '旧分类', active: false }];
  let catalogCoverage = 'ok', catalogFailed = false;
  const metricFailure = {}, pendingCompatibility = [];
  // Twelve rows per metric: enough to page, and wide enough to scroll inside a phone. The JSON lists the
  // naming field last (models) or the numeric user_id first (ranking), so a table that inherited the server's
  // field order would fail the header checks. Cache writes are explicit, including genuine zero;
  // the second user has no email on file.
  const longEmail = 'fixture-ranking-user-03@sub.example.test';
  let priceBasis = { credits_per_cny: '10', cny_per_usd: '7.20', effective_at: '2026-11-02T08:00:00Z' };
  let cashRows = [ { id: 1, date: '2026-11-01', paid_time: '19:07', direction: 'income', category: 'recharge', amount: '300.00', order_id: 88, source: 'order', revision: 1 }, { id: 2, date: '2026-11-02', direction: 'expense', category: 'subscription', amount: '500.00', source: 'manual', revision: 1 } ];
  function modelMetric(index, group) {
    const actual_cost = [72, 40, 20, null, 1.4][Math.min(index, 4)];
    const reference_cny = metricCoverage === 'ok' ? ['9.00', '3.00', '2.00', '3.00'][index] ?? null : null;
    const site_cny = group && actual_cost != null ? (actual_cost / 10).toFixed(2) : null;
    const missing = {};
    if (!group) missing.site_cny = '请选择按量分组';
    else if (site_cny == null) missing.site_cny = '扣费数据无效';
    if (reference_cny == null) missing.reference_cny = metricCoverage === 'ok' ? '未收录参考价' : '参考价暂不可用';
    const source = reference_cny == null ? null : index === 3 ? 'custom' : 'catalog';
    const status = !group ? 'scope' : site_cny == null ? 'invalid' : reference_cny == null ? (metricCoverage === 'ok' ? 'unpriced' : 'unavailable') : 'ok';
    return { actual_cost, calculation: { paid: actual_cost?.toString() ?? null, standard_cost: String(0.5 + index), parts: [] }, comparison: { status, source, site_cny, reference_cny, missing, difference_cny: status === 'ok' ? ['-1.80', '1.00', '0.00'][index] : null,
      percent: status === 'ok' ? ['-20.00', '33.33', '0.00'][index] : null } };
  }
  const metricReply = (route, group = '1') => route === '/analytics/models'
    ? { start_date: '2026-11-01', end_date: '2026-11-30', group_id: Number(group), groups: [{ id: 1, name: '按量分组', subscription_type: 'standard' }, { id: 2, name: '公开备用', subscription_type: 'standard' }], comparison: { scope: group ? 'standard' : 'mixed', basis: priceBasis,
      official: group && metricCoverage === 'ok' && metricRows ? { rows: 3, actual_cost: '132.00', site_cny: '13.20', reference_cny: '14.00', difference_cny: '-0.80', percent: '-5.71' } : null, excluded: metricCoverage === 'ok' && group ? Math.max(0, metricRows - 3) : metricRows }, pricing: { coverage: metricCoverage }, models: Array.from({ length: metricRows }, (_, index) => ({
      requests: 1250 + index, input_tokens: 1200000 + index, output_tokens: 1100000000 + index, cache_read_tokens: 5000 + index, cache_creation_tokens: index === metricRows - 1 ? 2000 + index : 0,
      total_tokens: 1101205000 + 3 * index + (index === metricRows - 1 ? 2000 + index : 0), cost: 0.5 + index, ...modelMetric(index, group),
      ...(metricCoverage === 'ok' ? { account_cost: 0.3 + index } : {}), model: index ? `fixture-model-${index + 1}` : 'fixture-model'
    })) }
    : { start_date: '2026-11-11', end_date: '2026-12-10', timezone: 'Asia/Shanghai', ranking: Array.from({ length: metricRows }, (_, index) => {
      const name = index ? `fixture-user-${index + 1}` : 'fixture-user';
      const email = index === 1 ? '' : index === 2 ? longEmail : `${name}@example.test`;
      // The long-list fixture returns explicit ranks out of order, including a tentative one.
      const rankInfo = metricRows === 70 && index < 2 ? { rank: 2 - index, tentative: index === 0 } : {};
      return { user_id: 7 + index, username: name, email, ...rankInfo, requests: 9 + index, input_tokens: 60 + index, output_tokens: 40 + index, tokens: 100 + index, actual_cost: 1.25 + index };
    }) };
  const settlements = [
    { month: '2026-10', start_date: '2026-10-01', end_date: '2026-10-31', timezone: 'Europe/London', rule_id: '2', actions: [
      { user_id: 101, rank: 1, amount: '80', actual_cost: '245.80', month: '2026-10', status: 'done', completed_at: '2026-11-01T00:02:00Z', note: '已核对余额记录' },
      { user_id: 102, rank: 2, amount: '30', actual_cost: '180.24', month: '2026-10', status: 'done', completed_at: '2026-11-01T00:02:00Z' },
      { user_id: 103, rank: 3, amount: '10', actual_cost: '128.60', month: '2026-10', status: 'needs_review', attempted_at: '2026-11-01T00:01:00Z', reason: 'fixture：发放结果未知，等待人工核对' }] },
    { month: '2026-09', start_date: '2026-09-01', end_date: '2026-09-30', timezone: 'Europe/London', rule_id: 'removed-rule', actions: [
      { user_id: 104, rank: 1, amount: '50', month: '2026-09', status: 'skipped' }] },
    { month: '2026-11', start_date: '2026-11-01', end_date: '2026-11-30', timezone: 'Europe/London', rule_id: '2', claim_expires_at: '2026-12-08T00:00:00Z', actions: [
      { user_id: 105, rank: null, award_type: 'economical', amount: '10', unit_price: '0.25', dual_honor: true, status: 'forfeited', forfeited_at: '2026-12-02T02:30:00Z' },
      { user_id: 106, rank: 2, award_type: 'rank', amount: '30', status: 'unclaimed', claim_expires_at: '2026-12-08T00:00:00Z' },
      { user_id: 107, rank: 3, award_type: 'rank', amount: '10', status: 'expired', expired_at: '2026-12-08T00:00:00Z' },
      { user_id: 105, rank: 1, award_type: 'rank', amount: '80', dual_honor: true, status: 'done', claimed_at: '2026-12-02T02:30:00Z' }] }
  ];
  const writes = [], errors = [], resources = [], pendingMetrics = [], requests = [];
  const fpTime = '2026-12-31T05:40:00Z';
  const fpAccounts = Array.from({ length: 13 }, (_, i) => ({ account_id: i + 1, account_name: `测试账号 ${i + 1}`, platform: 'openai',
    status: 'active', schedulable: true, enabled: false, isolated: false, running: false, actions: [], version: `v${i}` }));
  const fpPlan = { model: 'gpt-6.3-astra', method: 'text', api: 'responses', interval_minutes: 30, enabled: true,
    next_at: '2026-12-31T06:10:00Z', actions: ['disable'], resource: { ready: true } };
  const fpLast = { model: fpPlan.model, status: 'passed', prediction: fpPlan.model, probability: 0.98, manual: false,
    message: '指纹匹配', at: fpTime, method: 'text', round: 1, api: 'responses', elapsed_ms: 15780 };
  Object.assign(fpAccounts[1], fpPlan, { last: fpLast });
  Object.assign(fpAccounts[2], fpPlan, { schedulable: false, last: fpLast, dispatch_block: { reason: '账号未开启调度', until: null },
    last_skip: { at: '2026-12-31T06:00:00Z', message: '账号未开启调度，已跳过本次验证' } });
  const fpBlock = { reason: '账号用量已达到原站 95% 自动停调阈值（5 小时窗口）', until: '2027-01-01T10:00:00+00:00' };
  Object.assign(fpAccounts[3], { dispatch_block: fpBlock, resource: { ready: true } });
  Object.assign(fpAccounts[4], fpPlan, { last: { at: fpTime, status: 'error', model: fpPlan.model, method: 'double', api: 'cc',
    elapsed_ms: 18000, round: 2, manual: true, message: '有效样本 2/3 · 第 3 条响应未完整结束' } });
  const fpOptimistic = { strategy: 'optimistic', threshold: 90 };
  const fpRecheck = { ...fpLast, ...fpOptimistic, status: 'recheck', streak: 1, probability: 0.89, message: '置信度低于 90%' };
  Object.assign(fpAccounts[5], fpPlan, fpOptimistic, { streak: 1, next_at: '2026-12-31T05:50:00Z', last: fpRecheck });
  // A subsequent manual test uses its draft, not the plan, and leaves the second recheck due.
  Object.assign(fpAccounts[6], fpPlan, fpOptimistic, { threshold: 88, streak: 2, next_at: '2026-12-31T06:00:00Z',
    last: { ...fpLast, at: '2026-12-31T05:55:00Z', manual: true, strategy: 'pessimistic', threshold: 80, streak: 0 } });
  Object.assign(fpAccounts[7], fpPlan, fpOptimistic, { enabled: false, actions: ['resume'], streak: 0, next_at: null, last: fpRecheck });
  Object.assign(fpAccounts[11], fpPlan, fpOptimistic, { account_name: '主力线路', isolated: true, schedulable: false, actions: ['release', 'disable'], next_at: null, streak: 3,
    last: { ...fpLast, ...fpOptimistic, streak: 3, status: 'failed', prediction: 'gpt-5.6-luna', message: '模型指纹不符', probability: 0.99974487 },
    alert: { status: 'needs_review', total: 2, sent: 1, message: '邮件投递结果不明，请人工核对' } });
  let fpAction = '', fpFailure = false;
  const labels = { benchmark: '智商检测', pricing: '模型价格统计', ranking: '用户用量排名', catalog: '可用模型', operations: '站点收支公开', guide: '使用前必读', polls: '公告投票' };
  const guideDefaults = JSON.parse(await fs.readFile(path.join(root, 'helper/guide-content.json'), 'utf8'));
  let handbook = structuredClone(guideDefaults);
  // Uploaded illustrations keep their exact bytes so a regression proves the round trip; the real
  // server re-encodes, the point here is only that nothing is lost or corrupted on the way in.
  const uploadedGuideImages = {};
  let uploadGate = null;
  const guideAddress = () => publicOrigin ? `${publicOrigin}/_helper/guide` : '';
  const settings = () => ({ public_origin: publicOrigin, guide_public_url: guideAddress(), origin_source: 'stored', sub2api_public_origin: 'https://api.example.test', modules, menus: Object.entries(labels).map(([key, label]) => ({ key, id: `sub2api-helper-${key}`, label, url: `${publicOrigin}/_helper/features/${key}`, enabled: modules[key], icon_svg: '' })), ready: Boolean(publicOrigin), problems: [], in_sync: publicOrigin === syncedOrigin });
  const server = http.createServer(async (req, res) => {
    const url = new URL(req.url, 'http://localhost');
    if (url.pathname.startsWith('/_helper/api/admin/')) {
      // Binary uploads (octet-stream) must survive byte for byte; only JSON bodies are parsed.
      const parts = []; for await (const part of req) parts.push(part);
      const raw = Buffer.concat(parts);
      const body = /json/.test(req.headers['content-type'] || '') && raw.length ? JSON.parse(raw.toString('utf8')) : undefined;
      if (req.method !== 'GET') writes.push({ path: url.pathname, method: req.method, body, ifMatch: req.headers['if-match'], raw, auth: req.headers['authorization'], helperUi: req.headers['x-helper-ui'] });
      const route = url.pathname.slice('/_helper/api/admin'.length);
      requests.push({ method: req.method, path: route, search: url.search, auth: req.headers['authorization'] });
      let result = {}, code = 200, extraHeaders = {};
      if (route.startsWith('/analytics/')) {
        if (holdMetrics) { pendingMetrics.push(res); return; }
        if (metricFailure[route]) { code = metricFailure[route]; result = { detail: '此统计暂不可用' }; } else result = metricReply(route, url.searchParams.get('group_id') ?? '1');
      }
      if (route === '/model-latency') { result = { complete: true, date: '2026-12-23', timezone: 'Asia/Shanghai', updated_at: '2026-12-23T00:00:00+08:00', records: 0, models: [] }; }
      else if (route === '/compatibility') { if (holdCompatibility) { pendingCompatibility.push(res); return; } result = { checks: [], skip_automatic: skipAutomatic, update_skipped: skipAutomatic }; }
      if (route === '/compatibility/update-policy' && req.method === 'PUT') {
        assert.equal(typeof body.skip_automatic, 'boolean');
        skipAutomatic = body.skip_automatic; result = { skip_automatic: skipAutomatic };
      }
      if (route === '/appearance') {
        if (req.method === 'PUT') {
          if (failTheme) { code = 503; result = { detail: '模拟保存失败' }; }
          else siteAccent = body.accent;
        }
        if (code === 200) result = { accent: siteAccent };
      }
      if (route === '/connection') result = { configured: true, upstream_url: 'https://api.example.test', public_url: publicOrigin };
      else if (route === '/status') {
        if (unverified) { code = 401; result = { detail: '未授权' }; }
        else { const smtp = smtpSettings(); result = { upstream_url: 'https://api.example.test', public_url: publicOrigin, guide_public_url: guideAddress(), timezone: 'America/New_York', native_ui: nativeUI, mail_configured: smtp.configured, mail_source: smtp.source, mail_problem: smtp.problem, mail_problem_text: smtp.problem_text, version: 'fixture', engine: { running: true } }; }
      }
      else if (route === '/guide') {
        extraHeaders.ETag = '"guide-revision"';
        if (req.method === 'PUT') { assert.equal(req.headers['if-match'], '"guide-revision"'); handbook = body; }
        result = { document: handbook, defaults: guideDefaults, guide_public: modules.guide_public };
      }
      else if (route === '/guide/images' && req.method === 'POST') {
        if (uploadGate) { const wait = uploadGate; uploadGate = null; await wait; }
        // The real server answers only the opaque id; the payload is the administrator's raw file.
        const id = raw.length ? createHash('sha256').update(raw).digest('hex').slice(0, 32) : '';
        if (!id || (req.headers['content-type'] || '') !== 'application/octet-stream') { code = 422; result = { detail: '图片内容无效' }; }
        else { uploadedGuideImages[id] = Buffer.from(raw); result = { id }; }
      }
      else if (/^\/guide\/images\/[0-9a-f]{32}$/.test(route) && req.method === 'GET') {
        const id = route.split('/')[3];
        if (!uploadedGuideImages[id]) { code = 404; result = { detail: '图片不存在' }; }
        else {
          const bytes = uploadedGuideImages[id];
          const type = bytes[0] === 0xff && bytes[1] === 0xd8 ? 'jpeg' : bytes[0] === 0x52 ? 'webp' : 'png';
          result = { src: `data:image/${type};base64,${bytes.toString('base64')}` };
        }
      }
      else if (route === '/group-costs') {
        if (req.method === 'PUT') {
          assert.equal(req.headers['if-match'], '"cost-v1"');
          groupSnapshot.allocations = [body];
        }
        extraHeaders.ETag = groupSnapshot.allocations.length ? '"cost-v2"' : '"cost-v1"';
        result = groupSnapshot;
      }
      else if (route === '/price-comparison') {
        extraHeaders.ETag = '"basis-revision"';
        if (req.method === 'PUT') { assert.equal(req.headers['if-match'], '"basis-revision"'); priceBasis = { ...priceBasis, ...body }; }
        result = priceBasis;
      } else if (route === '/operations/categories') {
        if (req.method === 'POST') {
          assert.deepEqual(body, { name: '托管设备' });
          result = { id: 'custom_hosting', name: body.name, active: true }; costCategories.push(result);
        } else result = { items: costCategories, subscription_platforms: [{ id: 'openai', name: 'OpenAI' }, { id: 'zhipu', name: '智谱 GLM' }] };
      } else if (route === '/operations/categories/custom_hosting' && req.method === 'DELETE') {
        result = costCategories.find(item => item.id === 'custom_hosting'); result.active = false;
      } else if (route === '/operations/cost-items/preview-schedule') {
        result = { next_due: `${body.billing_month ? '2027-' + String(body.billing_month).padStart(2, '0') : '2026-12'}-${String(body.billing_day).padStart(2, '0')}` };
      } else if (route === '/operations/cost-items') {
        result = { items: pricingSettings.cost_items.map((item, index) => ({ ...item, index })) };
      } else if (route === '/operations') {
        const income = cashRows.filter(row => row.direction === 'income').reduce((sum, row) => sum + Number(row.amount), 0);
        const expense = cashRows.filter(row => row.direction === 'expense').reduce((sum, row) => sum + Number(row.amount), 0);
        const categories = Object.fromEntries(['income', 'expense'].map(side => [side, Object.entries(cashRows.filter(row => row.direction === side).reduce((totals, row) => ({ ...totals, [row.category]: (totals[row.category] || 0) + Number(row.amount) }), {})).map(([category, amount]) => ({ category, amount: amount.toFixed(2) }))]));
        result = { period: url.searchParams.get('period'), timezone: 'America/New_York', currency: 'CNY', summary: { income: income.toFixed(2), expense: expense.toFixed(2), net: (income - expense).toFixed(2) }, categories, items: cashRows, total: cashRows.length, sync: { state: 'never', last_complete_at: null, review_count: 0 } };
      } else if (route === '/operations/entries' && req.method === 'POST') {
        assert.match(req.headers['idempotency-key'], /^[a-f0-9]{32}$/);
        result = { ...body, id: 3, revision: 1, source: 'manual' }; cashRows.push(result);
      } else if (route === '/smtp-settings') {
        if (req.method === 'DELETE') { smtpSaved = false; result = { ok: true }; }
        else if (req.method === 'PUT' && !body.password) { code = 422; result = { detail: 'SMTP 密码格式无效' }; }
        else if (req.method === 'PUT' && rejectSmtpSave) { code = 409; result = { detail: '暂时无法读取 sub2api 的设置，邮件暂不可用' }; }
        else { if (req.method === 'PUT') smtpSaved = true; result = smtpSettings(); }
      }
      else if (route === '/smtp-settings/test' && req.method === 'POST') result = failSmtpTest ? { ok: false, problem: 'auth_failed', problem_text: 'SMTP 账号或密码不正确' } : { ok: true, problem: null, problem_text: null };
      else if (route === '/modules') {
        if (req.method === 'PUT') {
          if (Object.hasOwn(body, 'guide_public')) {
            assert.deepEqual(Object.keys(body), ['guide_public'], 'only the dedicated switch may grant or revoke public access');
            assert.equal(req.headers['if-match'], body.guide_public ? '"guide-revision"' : undefined, 'publication must match the checked version; revocation is unconditional');
            if (rejectModules || (body.guide_public && (!modules.guide || modules.visibility.guide !== 'user'))) { code = 409; result = { detail: '免登录设置未更新' }; }
            else modules.guide_public = body.guide_public;
          } else if (rejectModules) { code = 502; result = { detail: '上游菜单回读不一致' }; }
          else {
            modules = { ...body, guide_public: modules.guide_public && body.guide && body.visibility.guide === 'user' };
            syncedOrigin = publicOrigin;
          }
        }
        if (code === 200) result = modules;
      }
      else if (route === '/menu-settings') {
        if (req.method === 'GET' && rejectMenuRead) { code = 502; result = { detail: '上游菜单暂不可用' }; }
        if (req.method === 'PUT') { if (rejectSave) { code = 422; result = { detail: '此地址不能供用户访问' }; } else publicOrigin = body.public_origin; }
        if (code === 200) result = settings();
      }
      else if (route === '/menu-settings/sync') { if (rejectSync) { code = 502; result = { detail: '上游菜单回读不一致' }; } else { const changed = syncedOrigin !== publicOrigin; syncedOrigin = publicOrigin; result = { ...settings(), sync_status: 'verified', changed }; } }
      else if (route === '/accounts') result = [
        { id: 1, name: '跨夜免费额度账号', platform: 'anthropic', status: 'active', schedulable: true, group_ids: [1] },
        { id: 2, name: '超长名称测试账号_' + 'A'.repeat(95), platform: 'openai', status: 'active', schedulable: true, group_ids: [1] }
      ];
      else if (route === '/group-ops') result = { groups: [{ id: 1, name: '同平台分组', status: 'active', platform: 'openai', subscription_type: 'standard', rate_multiplier: '1.2', model_count: 2 }], native_ui: true, campaigns: [], timezone: 'Asia/Shanghai' };
      else if (route === '/group-ops/campaigns') result = { campaigns: [] };
      else if (route === '/subscription-exchange') {
        if (req.method === 'PUT') exchangeSettings = { enabled: body.enabled, offers: body.offers.map((offer, i) => ({
          ...offer, id: offer.id || `offer-${i + 1}`, group_name: exchangeGroup.name, platform: exchangeGroup.platform, stale: false })) };
        result = { ...exchangeSettings, groups: exchangeGroups };
      }
      else if (route === '/subscription-exchange/orders') result = { orders: [exchangeOrder] };
      else if (route === `/subscription-exchange/orders/${exchangeOrder.order_id}/reconcile` && req.method === 'POST') {
        Object.assign(exchangeOrder, { status: 'done', stage: 'done', available_actions: [], reconcile_note: body.note });
        result = { order: exchangeOrder };
      }
      else if (route === '/groups') result = [
        { id: 1, name: '主力订阅分组', status: 'active', subscription_type: 'subscription', rate_multiplier: 1 },
        { id: 2, name: '超长名称测试订阅分组_' + 'G'.repeat(95), status: 'active', subscription_type: 'subscription', rate_multiplier: 1 }
      ];
      else if (route === '/gallery') result = { groups: [71, 72].map(config_id => ({ config_id, group_id: 1, name: '主力订阅分组', model: `model-${config_id}`, key_id: 14, enabled: false, running: false, api_format: 'chat' })), timezone: 'Asia/Shanghai' };
      else if (route === '/gallery/options') result = { groups: [{ id: 1, name: '主力订阅分组' }], keys: [{ id: 14, group_id: 1, name: '画廊测试 Key' }], group_error: null, key_error: null };
      else if (route === '/gallery/comparison') result = { config: null, round: null };
      else if (route === '/fingerprints') {
        if (fpFailure) { code = 502; result = { detail: '账号目录不可用' }; }
        else result = { items: fpAccounts, native_ui: true, site_origin: origin };
      } else if (route === '/fingerprints/2/preview') {
        assert.deepEqual(body, { action: body.action, version: fpAccounts[1].version });
        fpAction = body.action;
        result = { token: 'mock-confirmation', message: '仅修改此账号的验证计划，不开启调度。' };
      } else if (route === '/fingerprints/2/confirm') {
        assert.deepEqual(body, { token: 'mock-confirmation' });
        const enabled = fpAction === 'resume';
        Object.assign(fpAccounts[1], { enabled, version: 'after-' + fpAction, actions: [enabled ? 'disable' : 'resume'], next_at: enabled ? fpPlan.next_at : null });
        result = { ok: true };
      }
      else if (route === '/settlements') { if (failSettlements) { code = 503; result = { detail: '结算记录暂不可用' }; } else result = settlements; }
      else if (route === '/pricing-models') {
        if (catalogFailed) { code = 503; result = { detail: '模型清单请求失败' }; }
        else result = { coverage: catalogCoverage, incomplete: true, notes: ['测试分组暂不可用'], days: 366,
          models: [...new Set(['fixture-empty', 'fixture-other', ...Object.keys(pricingSettings.model_prices)])].map(name => ({ name, used: name !== 'fixture-other', priced: Object.hasOwn(pricingSettings.model_prices, name) })) };
      }
      else if (route === '/pricing-settings/sync-model' && req.method === 'POST') {
        const tag = () => `"${createHash('sha256').update(JSON.stringify(pricingSettings)).digest('hex').slice(0, 32)}"`;
        if (syncModelMode === 'error') {
          code = 502; result = { detail: '官方模型库刷新失败，未能获取最新官方信息，已保留当前补录' };
        } else if (req.headers['if-match'] && req.headers['if-match'] !== tag()) {
          code = 412; result = { detail: '定价设置已被其他管理员修改，请重新打开页面后重试' };
        } else if (!Object.hasOwn(pricingSettings.model_prices, body.model)) {
          code = 404; result = { detail: '未找到该模型的补录记录' };
        } else if (syncModelMode === 'removed') {
          const nextPrices = { ...pricingSettings.model_prices }; delete nextPrices[body.model];
          pricingSettings = { ...pricingSettings, model_prices: nextPrices };
          result = { status: 'removed', model: body.model, synced_fields: ['input'], remaining_fields: [], settings: pricingSettings };
          extraHeaders = { ETag: tag() };
        } else if (syncModelMode === 'updated') {
          const nextEntry = { ...pricingSettings.model_prices[body.model], context_tokens: null };
          pricingSettings = { ...pricingSettings, model_prices: { ...pricingSettings.model_prices, [body.model]: nextEntry } };
          result = { status: 'updated', model: body.model, synced_fields: ['context_tokens'], remaining_fields: ['max_output_tokens'], settings: pricingSettings };
          extraHeaders = { ETag: tag() };
        } else {
          result = { status: 'unchanged', model: body.model, synced_fields: [], remaining_fields: ['input'], settings: pricingSettings };
          extraHeaders = { ETag: tag() };
        }
      }
      else if (route === '/pricing-settings') {
        // The same contract as the server: a content-derived ETag on reads, If-Match on writes.
        const tag = () => `"${createHash('sha256').update(JSON.stringify(pricingSettings)).digest('hex').slice(0, 32)}"`;
        if (req.method === 'PUT' && req.headers['if-match'] && req.headers['if-match'] !== tag()) {
          code = 412; result = { detail: '定价设置已被其他管理员修改，请重新打开页面后重试' };
        } else if (req.method === 'PUT' && Object.values(body.model_prices).some(price => Object.values(price).every(value => value === null))) {
          code = 422; result = { detail: '至少填写一种单价' };
        } else if (req.method === 'PUT' && Object.values(body.model_prices).some(price => Number(price.input) > 1000000)) {
          code = 422; result = { detail: [{ loc: ['body', 'model_prices', '...', 'input'], msg: 'Input should be less than or equal to 1000000', type: 'less_than_equal' }] };
        } else {
          if (req.method === 'PUT') pricingSettings = { ...body, cost_items: body.cost_items.map(item => {
            if (item.original_amount == null || item.amount != null) return item;
            const yuan = Number(item.original_amount) * (item.currency === 'USD' ? Number(priceBasis.cny_per_usd) : 1);
            return { ...item, entry_id: item.paid_at ? 10 : null, entry_state: item.paid_at ? 'valid' : null, cny_amount: yuan.toFixed(2), amount: (yuan * Number(priceBasis.credits_per_cny)).toFixed(2) };
          }) };
          result = pricingSettings; extraHeaders = { ETag: tag() };
        }
        // Simulate another administrator saving right after this read: the next write carries a stale tag.
        if (req.method === 'GET' && pricingConflict) {
          pricingConflict = false;
          pricingSettings = { ...pricingSettings, cost_items: [...pricingSettings.cost_items, { name: '他人新增', period: 'month', amount: '7' }] };
        }
      }
      else if (route === '/email-templates' || route.startsWith('/email-templates/')) {
        if (req.method === 'GET') result = emailTemplates;
        else if (req.method === 'POST' && route === `/email-templates/${builtin.id}/reset`) result = emailTemplates[0] = builtin;
        else if (req.method === 'POST') { const created = { id: String(emailTemplates.length + 1), ...body }; emailTemplates.push(created); result = created; }
        else if (req.method === 'PUT') { const id = route.split('/')[2]; const idx = emailTemplates.findIndex(t => String(t.id) === id); emailTemplates[idx] = { ...emailTemplates[idx], ...body, id }; result = emailTemplates[idx]; }
        else if (req.method === 'DELETE') { const id = route.split('/')[2]; emailTemplates = emailTemplates.filter(t => String(t.id) !== id); result = { ok: true }; }
      }
      else if (route === '/schedules' || route.startsWith('/schedules/')) {
        if (req.method === 'GET') result = schedules;
        else if (req.method === 'POST') { const created = { id: String(schedules.length + 1), ...body }; schedules.push(created); result = created; }
        else if (req.method === 'PUT') { const id = route.split('/')[2]; const idx = schedules.findIndex(s => String(s.id) === id); schedules[idx] = { ...schedules[idx], ...body, id }; result = schedules[idx]; }
      }
      else if (route === '/rules' || route.startsWith('/rules/')) {
        if (req.method === 'GET') result = rules;
        else if (req.method === 'POST') { const created = { id: String(rules.length + 1), ...body }; rules.push(created); result = created; }
        else if (req.method === 'PUT') { const id = route.split('/')[2]; const idx = rules.findIndex(r => String(r.id) === id); rules[idx] = { ...rules[idx], ...body, id }; result = rules[idx]; }
      }
      else if (route === '/automations' || route.startsWith('/automations/')) {
        const parts = route.split('/');
        if (req.method === 'GET') result = automations.filter(item => ['monthly_rewards', 'balance_below_usage'].includes(item.type));
        else if (limitAutomation && req.method === 'POST' && ['preview', 'run'].includes(parts[3])) {
          code = 429;
          extraHeaders['Retry-After'] = '42';
          result = { detail: parts[3] === 'preview' ? 'sub2api 请求过于频繁' : '请在 42 秒后重试' };
        }
        else if (req.method === 'POST' && parts[3] === 'preview') {
          if (delayPreviewMs > 0) await new Promise(resolve => setTimeout(resolve, delayPreviewMs));
          const item = automations.find(a => String(a.id) === parts[2]);
          result = item?.type === 'balance_below_usage'
            ? { type: item.type, actions: [{ user_id: 101, balance: '178.28', spent: '253.466' }], skipped: [], errors: [] }
            : { type: 'monthly_rewards', month: '2026-10', actions: [{ action: 'credit_balance', rank: 1, user_id: 101, amount: item?.rewards?.[0]?.amount ?? 0, status: 'ready' }], skipped: [], errors: [] };
        }
        else if (req.method === 'POST' && parts[3] === 'run') result = { executed: 1, actions: [{ action: 'credit_balance', user_id: 101, status: 'done' }], errors: [] };
        else if (req.method === 'POST') { const created = { id: String(automations.length + 1), ...body }; automations.push(created); result = created; }
        else if (req.method === 'PUT') { const id = parts[2]; const idx = automations.findIndex(a => String(a.id) === id); automations[idx] = { ...automations[idx], ...body, id }; result = automations[idx]; }
      }
      else if (route === '/users') {
        if (url.searchParams.get('with_marks') === 'true') {
          if (failCombined) { code = 503; result = { detail: '用户列表暂时不可用' }; }
          else result = { users: reminderUsers, summaries: serveSummaries(), marks: { ...reminderMarks } };
        } else result = reminderUsers;
      }
      else if (route === '/reminder-marks') result = { marks: { ...reminderMarks } };
      else if (route === '/mail-summaries') result = { summaries: serveSummaries() };
      else if (/^\/users\/\d+\/balance-flag\/dismiss$/.test(route) && req.method === 'POST') {
        const id = route.split('/')[2], flag = balanceFlags[id];
        if (!flag || flag.flag !== body?.balance_flag_id) { code = 409; result = { detail: '余额标记已变化或已解除，请刷新后重试' }; }
        else { delete balanceFlags[id]; result = { ok: true }; }
      }
      else if (/^\/users\/\d+\/mail-marks\/clear$/.test(route) && req.method === 'POST') {
        const id = Number(route.split('/')[2]);
        // Only the mail half is cleared: a live balance flag keeps its own colour and its own action.
        result = { ok: true, cleared: Boolean(mailState[id] || reminderMarks[id]), reminded: Boolean(mailState[id]?.reminded), count: mailState[id]?.count || 0 };
        delete mailState[id]; delete reminderMarks[id];
      }
      else if (req.method === 'DELETE' && /^\/mail-history\/\d+$/.test(route)) {
        const index = mailHistoryEntries.findIndex(entry => entry.id === Number(route.split('/')[2]));
        if (index < 0) { code = 404; result = { detail: '找不到该邮件发送记录' }; }
        else { mailHistoryEntries.splice(index, 1); result = { ok: true }; }
      }
      else if (route === '/mail-history/25') result = { subject: '测试主题 #25', body: '您好 user-1\n<img src=x>内容按纯文本展示' };
      else if (route === '/mail-history') {
        if (failMailHistory) { code = 503; result = { detail: '邮件发送记录暂不可用' }; }
        else {
          const page = Math.max(1, Number(url.searchParams.get('page')) || 1);
          const size = Math.min(100, Math.max(1, Number(url.searchParams.get('page_size')) || 20));
          const kind = url.searchParams.get('kind') || 'all';
          const maxParam = url.searchParams.has('max_id') ? Number(url.searchParams.get('max_id')) : null;
          const byKind = mailHistoryEntries.filter(entry =>
            kind === 'all' ? true : kind === 'manual' ? ['manual_console', 'manual_native'].includes(entry.kind) : entry.kind === kind);
          const scoped = maxParam ? byKind.filter(entry => entry.id <= maxParam) : byKind;
          const snapshot = maxParam ?? (scoped.length ? Math.max(...scoped.map(entry => entry.id)) : null);
          result = { items: scoped.slice((page - 1) * size, page * size), page, page_size: size, total: scoped.length, max_id: snapshot };
        }
      }
      else if (/^\/users\/\d+\/reminder-(preview|test)$/.test(route)) {
        const user = reminderUsers.find(u => String(u.id) === route.split('/')[2]);
        const rule = rules.find(r => r.id === String(body?.rule_id ?? url.searchParams.get('rule_id')));
        if (!rule || !user) { code = 404; result = { detail: '未找到规则或用户' }; }
        else {
          const token = previewToken(user.id, rule.id);
          if (req.method === 'GET' && route.endsWith('/reminder-preview')) result = { rule_id: Number(rule.id), rule_name: rule.name, rule_enabled: rule.enabled,
            disable_after_email: rule.disable_after_email, recipient: user.email, subject: rule.subject.replace('{username}', user.username), body: rule.body.replace('{username}', user.username), idle: false, last_used_at: null, token };
          else if (req.method === 'POST' && route.endsWith('/reminder-test')) {
            if (rejectReminder || body.token !== token) { code = 409; result = { detail: '规则或用户资料在预览后发生了变化，请重新预览后再发送' }; }
            else {
              reminderMarks[user.id] = { rule_id: body.rule_id, rule_name: rule.name, at: reminderAt };
              const prev = mailState[user.id] || { reminded: false, idle_reminder: null, reminder_test: null, manual: null, count: 0 };
              mailState[user.id] = { ...prev, reminded: true, reminder_test: { rule_id: body.rule_id, rule_name: rule.name, at: reminderAt }, last_at: reminderAt, last_kind: 'reminder_test', count: prev.count + 1, tone: 'yellow', tone_label: `已发测试提醒（${rule.name}）`, tone_at: reminderAt };
              mailHistoryEntries.unshift({ id: nextMailHistoryId++, at: reminderAt, kind: 'reminder_test', user_id: user.id, recipient: user.email, username: user.username, rule_id: body.rule_id, rule_name: rule.name, subject: rule.subject.replace('{username}', user.username), actor_id: 1 });
              result = { ok: true, at: reminderAt };
            }
          }
        }
      }
      else if (route === '/audit') {
        // Twenty-five realistic rows, newest first like store.audits(). Pagination is opt-in: without
        // the query the endpoint answers the bare list the pre-pagination server always sent.
        if (auditGate) { const wait = auditGate; auditGate = null; await wait; }
        if (failAudit) { code = 503; result = { detail: '执行记录暂不可用' }; }
        else if (!url.searchParams.has('page') && !url.searchParams.has('page_size') && !url.searchParams.has('max_id') && !url.searchParams.has('archived')) result = auditScoped(false);
        else {
          const page = Math.max(1, Number(url.searchParams.get('page')) || 1);
          const size = Math.min(100, Math.max(1, Number(url.searchParams.get('page_size')) || 20));
          const maxParam = url.searchParams.has('max_id') ? Number(url.searchParams.get('max_id')) : null;
          const base = auditScoped(url.searchParams.get('archived') === 'true');
          const scoped = maxParam ? base.filter(entry => entry.id <= maxParam) : base;
          const snapshot = maxParam ?? (scoped.length ? Math.max(...scoped.map(entry => entry.id)) : null);
          result = { items: scoped.slice((page - 1) * size, page * size), page, page_size: size, total: scoped.length, max_id: snapshot };
        }
      }
      else if (route === '/audit/archive/preview') {
        const maxParam = Number(url.searchParams.get('max_id'));
        const pendingRows = auditEntries.filter(entry => entry.id > auditBoundary && entry.id <= maxParam);
        const live = auditEntries.length ? Math.max(...auditEntries.map(entry => entry.id)) : null;
        result = { max_id: maxParam, pending: pendingRows.length,
          failed: pendingRows.filter(entry => entry.status === 'error').length,
          warning: pendingRows.filter(entry => entry.status === 'warning').length,
          archived_total: auditScoped(true).length, retention: 10000,
          stale: Boolean((live !== null && maxParam > live) || !auditEntries.some(entry => entry.id === maxParam)) };
      }
      else if (route === '/audit/archive' && req.method === 'POST') {
        const live = auditEntries.length ? Math.max(...auditEntries.map(entry => entry.id)) : null;
        if (body.max_id <= auditBoundary) {
          result = { archived_through: auditBoundary, newly_archived: 0, archived_total: auditScoped(true).length, current_total: auditScoped(false).length, retention: 10000 };
        } else if (live === null || body.max_id > live || !auditEntries.some(entry => entry.id === body.max_id)) {
          code = 409; result = { detail: '记录快照已过期，请刷新执行记录后重试' };
        } else {
          const pendingRows = auditEntries.filter(entry => entry.id > auditBoundary && entry.id <= body.max_id);
          const counts = { pending: pendingRows.length, failed: pendingRows.filter(entry => entry.status === 'error').length, warning: pendingRows.filter(entry => entry.status === 'warning').length };
          if (body.pending !== counts.pending || body.failed !== counts.failed || body.warning !== counts.warning) {
            code = 409; result = { detail: '记录数量在确认期间发生变化，请刷新执行记录后重试' };
          } else {
            auditBoundary = body.max_id;
            result = { archived_through: auditBoundary, newly_archived: counts.pending, archived_total: auditScoped(true).length, current_total: auditScoped(false).length, retention: 10000 };
          }
        }
      }
      res.writeHead(code, { 'Content-Type': 'application/json', ...extraHeaders }); res.end(JSON.stringify(result)); return;
    }
    if (url.pathname === '/favicon.ico') { res.writeHead(204); res.end(); return; }
    if (url.pathname === '/host.css') { res.writeHead(200, { 'Content-Type': 'text/css' }); res.end('body{margin:0}.host{padding:16px}.native-reference{display:flex;align-items:center;gap:16px;margin-bottom:16px}.native-reference input{width:220px}.host iframe{display:block;width:100%;height:1100px;border:0}'); return; }
    if (url.pathname === '/host') { res.writeHead(200, { 'Content-Type': 'text/html' }); res.end('<!doctype html><html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/_helper/static/style.css"><link rel="stylesheet" href="/host.css"></head><body><main class="host"><div class="native-reference"><button class="btn btn-primary">原生按钮</button><input class="input" value="原生输入框"></div><iframe title="助手嵌入界面" src="/_helper/console#modules"></iframe></main></body></html>'); return; }
    if (/^\/_helper\/static\/guides\/[a-z-]+\.webp$/.test(url.pathname)) {
      // A missing built-in illustration is a real 404 (and fails the resource audit at the end):
      // standing in for it would hide exactly the packaging mistake these pages are meant to catch.
      try {
        const illustration = await fs.readFile(path.join(root, 'helper/static/guides', path.basename(url.pathname)));
        res.writeHead(200, { 'Content-Type': 'image/webp' });
        res.end(illustration);
      } catch (_) {
        res.writeHead(404, { 'Content-Type': 'text/plain' });
        res.end('missing illustration');
      }
      return;
    }
    const asset = url.pathname.startsWith('/_helper/static/');
    const file = path.join(root, 'helper/static', asset ? path.basename(url.pathname) : 'index.html');
    let content = await fs.readFile(file, 'utf8');
    if (url.pathname === '/_helper/console') content = content.replace('</head>', '<link rel="stylesheet" href="/_helper/static/native-console.css"></head>');
    res.writeHead(200, { 'Content-Type': file.endsWith('.js') ? 'text/javascript' : file.endsWith('.css') ? 'text/css' : 'text/html', 'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-src 'self'; object-src 'none'" }); res.end(content);
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const origin = `http://127.0.0.1:${server.address().port}`;
  const browser = await chromium.launch({ executablePath: process.env.HELPER_CHROMIUM_PATH || '/usr/bin/chromium', headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] });
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 1000 }, locale: 'zh-CN' });
    page.on('pageerror', error => errors.push(error.message));
    page.on('console', item => { if (item.type() === 'error' && !/Failed to load resource/.test(item.text())) errors.push(item.text()); });
    page.on('response', response => { if (response.url().includes('/_helper/static/')) resources.push({ status: response.status(), url: response.url() }); });
    page.on('request', request => assert.equal(new URL(request.url()).origin, origin, 'console assets never request placeholder/external images'));
    let confirmDialogs = true;
    page.on('dialog', dialog => confirmDialogs ? dialog.accept() : dialog.dismiss());
    await page.addInitScript(() => {
      Object.defineProperty(navigator, 'clipboard', { value: { writeText: async text => { window.copiedText = text; } } });
      sessionStorage.setItem('helper_setup_session', 'fixture-only');
      sessionStorage.setItem('helper_native_console_session', 'fixture-native-only');
      // The main page stays in the background so the users list's minute reader stays quiet and the
      // request log carries only what each step itself asks for; foreground/background cycles are
      // driven explicitly where they are part of the test, and the clock page covers the live reader.
      let hidden = true;
      Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden });
      window.__setHidden = value => { hidden = Boolean(value); document.dispatchEvent(new Event('visibilitychange')); };
    });
    await page.goto(origin + '/_helper/setup#modules');
    await page.locator('[data-module=benchmark]').waitFor();
    assert.equal(await page.locator('[name=public_origin], .menu-settings-status').count(), 2);
    assert(!(await page.locator('#main').innerText()).includes('以下为已保存配置'));
    assert.deepEqual(await page.locator('#navigation .nav-item').allTextContents(), ['用户运营', '账号与分组', '智商检测', '排名与奖励', '站点经营', '功能与菜单', '外观', '运行与系统']);
    const nav = page.locator('.settings-tabs-shell');
    const tabStyle = () => nav.evaluate(shell => {
      const selected = shell.querySelector('a[aria-current=page]');
      const rect = selected.getBoundingClientRect(), bar = shell.querySelector('nav').getBoundingClientRect();
      return { sticky: getComputedStyle(shell).position, underline: getComputedStyle(selected, '::after').height,
        visible: rect.left >= bar.left - 1 && rect.right <= bar.right + 1,
        widths: [...shell.querySelectorAll('a')].map(a => a.offsetWidth),
        clipped: [...shell.querySelectorAll('a')].some(a => a.scrollWidth > a.clientWidth + 1) };
    });
    const desktopTabs = await tabStyle();
    assert.equal(desktopTabs.sticky, 'sticky'); assert.equal(desktopTabs.underline, '2px');
    assert.equal(new Set(desktopTabs.widths).size, 1, 'evenly spaced settings tabs');
    await nav.locator('.active').focus();
    await page.keyboard.press('End'); assert.equal(await nav.locator(':focus').textContent(), '运行与系统');
    await page.keyboard.press('ArrowRight'); assert.equal(await nav.locator(':focus').textContent(), '用户运营');
    assert.equal(await nav.locator('.active').textContent(), '功能与菜单', 'moving focus must not navigate or discard a draft');
    await nav.locator('.active').focus();
    assert.equal(await page.locator('.connection-card').isVisible(), false, 'verified sessions do not add a second header above settings');
    assert.equal(await page.locator('#connection-form').isVisible(), false, 'connected setup hides credential input form by default');
    assert.equal(await page.locator('#connection-key').count(), 1, 'one shared connection form, not a second credential prompt');
    const switches = page.locator('.module-tools .helper-switch');
    assert.equal(await switches.count(), 7);
    await page.getByRole('button', { name: '管理投票', exact: true }).waitFor();
    const measureSwitches = async () => {
      const measured = await switches.evaluateAll(nodes => nodes.map(node => {
        const track = node.querySelector('.switch').getBoundingClientRect();
        const card = node.closest('.module-card'), heading = card.querySelector('h2').getBoundingClientRect();
        const icon = card.querySelector('.module-icon svg');
        return { width: track.width, height: track.height, cardHeight: card.offsetHeight, cardWidth: card.offsetWidth, titleLeft: heading.left,
          aligned: Math.abs(heading.top + heading.height / 2 - track.top - track.height / 2) < 2,
          iconSize: icon.getBoundingClientRect().width, color: getComputedStyle(icon).color,
          label: node.querySelector('input').getAttribute('aria-label') };
      }));
      assert.equal(measured.length, 7);
      assert.equal(new Set(measured.map(card => card.cardHeight)).size, 1, 'all seven feature cards have equal height');
      const widths = measured.map(card => card.cardWidth);
      assert(Math.max(...widths) - Math.min(...widths) <= 1, 'columns share available width, including the last row');
      assert(new Set(measured.map(item => item.color)).size >= 5, 'each feature has a distinct accent');
      for (const item of measured) {
        assert.equal(item.iconSize, 16);
        assert(item.aligned && item.label.startsWith('启用'), 'compact switch beside heading with a meaningful accessible name');
        assert(Math.abs(item.width - 44) < 1 && Math.abs(item.height - 24) < 1);
        assert(item.cardHeight < 265, 'short card instead of the old stretched panel');
      }
      return measured;
    };
    await measureSwitches();
    assert.equal(await page.locator('img').count(), 0, 'console icons use real local inline SVG, never fake raster assets');
    // The green custom-menu icons belong to sub2api's sidebar, not either surface in the Helper console.
    for (const [selector, names] of [
      ['#navigation .nav-item', ['users', 'database', 'sparkles', 'trophy', 'chartBar', 'grid', 'sun', 'shield']],
      ['.module-icon', ['sparkles', 'chartBar', 'trophy', 'cube', 'creditCard', 'infoCircle', 'checkCircle']],
    ]) {
      const actual = await page.locator(`${selector} svg`).evaluateAll(nodes => nodes.map(n => n.innerHTML));
      assert.deepEqual(actual, await page.evaluate(keys => keys.map(key => helperIcon(key).innerHTML), names));
    }
    assert(await page.locator('.module-icon svg path').evaluateAll(nodes => nodes.every(node => node.getAttribute('d') && node.getBBox().width > 0)));
    // The handbook can be edited while its menu is off. Edits preview locally and never publish a menu.
    const guideButton = page.getByRole('button', { name: '编辑图文', exact: true });
    const guideEditor = page.locator('dialog.onb-editor-dialog');
    await guideButton.click();
    const chapterTitle = guideEditor.getByLabel('章节标题', { exact: true });
    await chapterTitle.waitFor();
    assert.equal(await chapterTitle.inputValue(), '创建 API 密钥');
    await chapterTitle.fill('如何建密钥');
    await guideEditor.locator('[data-onb="preview"]').getByText('如何建密钥', { exact: true }).waitFor();
    await guideEditor.getByRole('tab', { name: /请求报错/ }).click();
    await guideEditor.locator('[data-onb="preview"]').getByText(/500 \/ 502/).first().waitFor();
    const putGuide = page.waitForResponse(r => r.url().endsWith('/admin/guide') && r.request().method() === 'PUT');
    await guideEditor.getByRole('button', { name: '保存', exact: true }).click();
    assert.equal((await putGuide).status(), 200);
    assert.equal(handbook.chapters[0].title, '如何建密钥');
    assert.equal(modules.guide, false);
    // The built-in document carries no markers, so the preview keeps the verbatim single-paragraph shape.
    assert.equal(await guideEditor.locator('[data-onb="preview"] .onb-md').count(), 0, 'plain handbook text never builds the Markdown container');
    assert((await guideEditor.locator('[data-onb="preview"] .gh-step-text').count()) >= 1, 'plain steps still render as the original text paragraph');
    // Chapters can be added and removed; the five built-ins keep their ids, a new one gets an opaque id.
    await guideEditor.getByRole('button', { name: '添加章节', exact: true }).click();
    await chapterTitle.fill('常见问题');
    const addedStep = guideEditor.locator('[data-onb-step="0"]').first();
    await addedStep.locator('input').first().fill('先看公告');
    const addedText = addedStep.locator('textarea').first();
    await addedText.fill('站点公告里会写明维护时间。');
    // The bold control wraps the selection in ** markers, unwraps it on a second press and drops a
    // placeholder pair at the caret when nothing is selected; the hint states the supported subset.
    const boldButton = addedStep.getByRole('button', { name: '加粗选中文字', exact: true });
    await boldButton.waitFor();
    await addedStep.getByText(/支持 \*\*加粗\*\*、\*斜体\*、`代码`/).waitFor();
    await addedText.evaluate(node => { node.focus(); node.setSelectionRange(2, 4); });
    await boldButton.click();
    assert.equal(await addedText.inputValue(), '站点**公告**里会写明维护时间。', 'the bold button wraps the selected characters');
    await boldButton.click();
    assert.equal(await addedText.inputValue(), '站点公告里会写明维护时间。', 'pressing it again on the same selection unwraps the markers');
    await addedText.evaluate(node => { node.focus(); node.setSelectionRange(0, 0); });
    await boldButton.click();
    assert.equal(await addedText.inputValue(), '**加粗文字**站点公告里会写明维护时间。', 'an empty selection inserts a placeholder pair at the caret');
    const richMarkdown = '先看**必读**公告，再*稍等*片刻；命令用 `systemctl restart demo`。\n记住：\n- **不要**贴出密钥\n- 注意 `*` 原样\n1. 第一项\n2. 第二项\n未闭合 **标记 与算式 2 * 3 * 4 保持原文。\n***三星*** 不成对；跨行 **标记\n换行后** 也不再闭合。\n<script>alert("x")</script> 与 ![图](https://evil.example.test/x.png) 与 [链接](https://evil.example.test) 都按文本显示。';
    const lines = '第一行\n- 第二行\n\n1. 第三行';
    await addedText.fill(lines);
    await addedText.selectText();
    await boldButton.click();
    assert.equal(await addedText.inputValue(), '**第一行**\n- **第二行**\n\n1. **第三行**');
    await guideEditor.locator('[data-onb="preview"] strong').nth(2).waitFor();
    await boldButton.click();
    assert.equal(await addedText.inputValue(), lines);
    await addedText.fill('价格*数量**重点**');
    await guideEditor.locator('[data-onb="preview"] strong').getByText('重点', { exact: true }).waitFor();
    assert.equal(await guideEditor.locator('[data-onb="preview"] em').count(), 0);
    await addedText.fill(richMarkdown);
    await guideEditor.locator('[data-onb="preview"]').getByText('常见问题', { exact: true }).waitFor();
    const preview = guideEditor.locator('[data-onb="preview"]');
    await preview.locator('.onb-md').waitFor();
    assert.deepEqual(await preview.locator('strong').allTextContents(), ['必读', '不要'], 'paired ** renders bold, inside paragraphs and list items alike');
    assert.deepEqual(await preview.locator('em').allTextContents(), ['稍等'], 'paired single asterisks render italic');
    assert.deepEqual(await preview.locator('code').allTextContents(), ['systemctl restart demo', '*'], 'backticks render inline code and asterisks inside code stay literal');
    assert.deepEqual(await preview.locator('ul.onb-md-list li').allTextContents(), ['不要贴出密钥', '注意 * 原样'], 'dash lines become one unordered list');
    assert.deepEqual(await preview.locator('ol.onb-md-list li').allTextContents(), ['第一项', '第二项'], 'numbered lines become one ordered list');
    assert.equal(await preview.locator('script').count(), 0, 'raw HTML never becomes an element');
    assert.equal(await preview.locator('img').count(), 0, 'image syntax never builds a request');
    assert.equal(await preview.locator('a').count(), 0, 'link syntax never builds an anchor');
    const previewText = await preview.textContent();
    assert(previewText.includes('<script>alert("x")</script>'), 'raw HTML stays verbatim text');
    assert(previewText.includes('![图](https://evil.example.test/x.png)'), 'image syntax stays verbatim text');
    assert(previewText.includes('[链接](https://evil.example.test)'), 'link syntax stays verbatim text');
    assert(previewText.includes('未闭合 **标记'), 'unclosed markers stay verbatim');
    assert(previewText.includes('2 * 3 * 4'), 'plain asterisks between spaces stay verbatim');
    assert(previewText.includes('***三星***'), 'runs of three stars never lose characters');
    assert(previewText.includes('跨行 **标记\n换行后** 也不再闭合'), 'markers never pair across line breaks');
    let putAdded = page.waitForResponse(r => r.url().endsWith('/admin/guide') && r.request().method() === 'PUT');
    await guideEditor.getByRole('button', { name: '保存', exact: true }).click();
    assert.equal((await putAdded).status(), 200);
    assert.equal(handbook.chapters.length, 6);
    assert.equal(handbook.chapters[5].steps[0].text, richMarkdown, 'the document saves the markers verbatim, never rendered HTML');
    assert.match(handbook.chapters[5].id, /^c[0-9a-f]{8}$/);
    assert.deepEqual(handbook.chapters.slice(0, 5).map(chapter => chapter.id), ['keys', 'topup', 'status', 'models', 'errors']);
    const removeChapter = guideEditor.getByRole('button', { name: '删除当前章节及其全部步骤', exact: true });
    await removeChapter.click(); await removeChapter.click();
    await guideEditor.getByRole('tab', { name: /请求报错/ }).waitFor();
    putAdded = page.waitForResponse(r => r.url().endsWith('/admin/guide') && r.request().method() === 'PUT');
    await guideEditor.getByRole('button', { name: '保存', exact: true }).click();
    assert.equal((await putAdded).status(), 200);
    assert.deepEqual(handbook.chapters.map(chapter => chapter.id), ['keys', 'topup', 'status', 'models', 'errors'], 'a removed chapter is gone from the saved document');
    await page.keyboard.press('Escape'); await guideEditor.waitFor({ state: 'hidden' });
    await guideButton.click(); await chapterTitle.waitFor();
    assert.equal(await chapterTitle.inputValue(), '如何建密钥');
    await page.keyboard.press('Escape'); await guideEditor.waitFor({ state: 'hidden' });
    // A replaced illustration is one real upload: raw octet-stream bytes to the server, an opaque id
    // back, the preview painted from the authenticated read — and the save carries only the reference.
    const uploadPngBase64 = 'iVBORw0KGgoAAAANSUhEUgAAAAgAAAAGCAIAAABxZ0isAAAAGklEQVR4nGM8ISfHIMKAiVgYGOQYsAF6SAAAEqECPELzXk8AAAAASUVORK5CYII=';
    const uploadPngBytes = Buffer.from(uploadPngBase64, 'base64');
    const uploadFilePath = path.join(directory, 'handbook-upload.png');
    await fs.writeFile(uploadFilePath, uploadPngBytes);
    await guideButton.click(); await chapterTitle.waitFor();
    assert.equal(await chapterTitle.inputValue(), '如何建密钥');
    const keysFirstStep = guideEditor.locator('[data-onb-step="0"]').first();
    await keysFirstStep.locator('img').first().waitFor();
    assert((await keysFirstStep.locator('img').first().getAttribute('src')).endsWith('/_helper/static/guides/keys.webp'), 'the built-in illustration of the first step comes from the local assets');
    const keysSecondStep = guideEditor.locator('[data-onb-step="1"]').first();
    await keysSecondStep.getByText('还没有配图', { exact: true }).waitFor();
    assert.equal(await keysSecondStep.locator('img').count(), 0, 'the second default step starts without a picture');
    const uploadSaveButton = guideEditor.getByRole('button', { name: '保存', exact: true });
    assert.equal(await uploadSaveButton.isEnabled(), true);
    let releaseUpload;
    uploadGate = new Promise(resolve => { releaseUpload = resolve; });
    await keysSecondStep.locator('input[type=file]').setInputFiles({ name: 'step.png', mimeType: 'image/png', buffer: uploadPngBytes });
    await keysSecondStep.getByText('正在上传…', { exact: true }).waitFor();
    assert.equal(await uploadSaveButton.isDisabled(), true, 'saving stays impossible while an upload is in flight');
    assert.equal(Object.keys(uploadedGuideImages).length, 0, 'a held upload commits nothing yet');
    releaseUpload();
    await keysSecondStep.getByText('更换图片', { exact: true }).waitFor();
    assert.equal(await uploadSaveButton.isEnabled(), true, 'the save is released once the upload finishes');
    assert.equal(Object.keys(uploadedGuideImages).length, 1);
    const uploadedId = Object.keys(uploadedGuideImages)[0];
    const uploadWrite = writes.filter(w => w.method === 'POST' && w.path === '/_helper/api/admin/guide/images')[0];
    assert(uploadWrite, 'the upload reached the admin image endpoint');
    assert.equal(uploadWrite.auth, 'Bearer fixture-only');
    assert.equal(uploadWrite.helperUi, '1');
    assert.equal(uploadWrite.body, undefined, 'the upload body is never mistaken for JSON');
    assert(Buffer.isBuffer(uploadWrite.raw) && uploadWrite.raw.equals(uploadPngBytes), 'the server receives the exact bytes of the chosen file');
    const keysPreview = keysSecondStep.locator('img').first();
    await keysPreview.waitFor();
    assert.equal(await keysPreview.getAttribute('src'), `data:image/png;base64,${uploadPngBase64}`, 'the preview paints the bytes the image endpoint answered');
    assert(requests.filter(r => r.method === 'GET' && r.path === `/guide/images/${uploadedId}`).length >= 1, 'the preview reads the image back through the authenticated endpoint');
    // A file type the pipeline does not take never reaches the server and is stated in place.
    await keysSecondStep.locator('input[type=file]').setInputFiles({ name: 'step.gif', mimeType: 'image/gif', buffer: Buffer.from('R0lGODlhAQABAAAAACw=', 'base64') });
    await guideEditor.getByText('仅支持 PNG、JPEG 或 WebP 图片', { exact: true }).waitFor();
    assert.equal(Object.keys(uploadedGuideImages).length, 1, 'the rejected file never reaches the server');
    await uploadSaveButton.click();
    await guideEditor.getByText('已保存。用户端「使用前必读」使用新内容；菜单是否显示仍由功能开关控制。', { exact: true }).waitFor();
    assert.equal(handbook.chapters[0].steps[1].image, uploadedId, 'the saved document carries only the opaque reference');
    assert.equal(writes.filter(w => w.method === 'PUT' && w.path === '/_helper/api/admin/guide').at(-1).body.chapters[0].steps[1].image, uploadedId, 'the save sends the reference, never the bytes');
    assert.equal(modules.guide, false, 'uploading and saving the handbook never publishes the menu');
    await page.keyboard.press('Escape'); await guideEditor.waitFor({ state: 'hidden' });
    // Reopening shows the saved picture from the stored document; nothing is re-uploaded or lost.
    await guideButton.click(); await chapterTitle.waitFor();
    const reopenedStep = guideEditor.locator('[data-onb-step="1"]').first();
    const reopenedImage = reopenedStep.locator('img').first();
    await reopenedImage.waitFor();
    assert((await reopenedImage.getAttribute('src')).startsWith('data:image/png;base64,'), 'the saved illustration still displays after reopening the editor');
    const imageReads = requests.filter(r => r.method === 'GET' && r.path === `/guide/images/${uploadedId}`);
    assert(imageReads.length >= 1 && imageReads.every(r => r.auth === 'Bearer fixture-only'), 'every image read carries the admin session');
    assert.equal(writes.filter(w => w.method === 'POST' && w.path === '/_helper/api/admin/guide/images').length, 1, 'reopening never uploads again');
    await page.keyboard.press('Escape'); await guideEditor.waitFor({ state: 'hidden' });
    const originInput = page.locator('[name=public_origin]');
    const rankingModule = page.locator('.module-card').filter({ has: page.getByRole('heading', { name: '用户用量排名' }) });
    const catalogModule = page.locator('.module-card').filter({ has: page.getByRole('heading', { name: '可用模型' }) });
    const adminSwitch = rankingModule.getByRole('checkbox', { name: '管理员参与排名' });
    const gotoPage = async hash => { await page.goto(`${origin}/_helper/setup#${hash}`); };
    const expectSection = async (hash, selector) => {
      await gotoPage(hash); await page.locator(selector).waitFor();
      assert.equal(await page.locator('.helper-subnav, .helper-subtab, [data-gallery-tab]').count(), 0);
    };
    const appearanceReads = requests.length;
    await gotoPage('appearance');
    await page.locator('#navigation a[href="#appearance"][aria-current="page"]').waitFor();
    assert.equal(await originInput.count(), 0);
    const accentCard = page.locator('#system-accent');
    const saveAccent = accentCard.getByRole('button', { name: '保存主题色' });
    const startWrites = writes.length;
    for (const key of ['blue', 'amber', 'rose', 'indigo', 'teal']) {
      await accentCard.locator(`input[value="${key}"]`).check();
      assert.equal(await accentCard.locator('.accent-sample').getAttribute('data-accent'), key);
      assert.equal(await page.locator('html').getAttribute('data-accent'), 'teal');
    }
    assert.equal(writes.length, startWrites, 'a draft is not published');
    await accentCard.locator('input[value="blue"]').check();
    failTheme = true; await saveAccent.click(); await accentCard.getByText('模拟保存失败').waitFor();
    assert.equal(await page.locator('html').getAttribute('data-accent'), 'teal');
    failTheme = false; await saveAccent.click(); await page.locator('html[data-accent=blue]').waitFor();
    assert.equal(siteAccent, 'blue');
    await accentCard.getByRole('button', { name: '恢复默认' }).click(); await saveAccent.click();
    await page.locator('html[data-accent=teal]').waitFor();
    assert(writes.slice(startWrites).every(w => w.path === '/_helper/api/admin/appearance' && w.method === 'PUT'));
    assert(!requests.slice(appearanceReads).some(r => ['/model-latency', '/audit', '/smtp-settings', '/modules', '/menu-settings'].includes(r.path)));
    const menuReads = requests.length;
    await expectSection('menu', '#system-menu');
    await page.getByText('上游菜单与已保存的配置一致。', { exact: true }).waitFor();
    assert.equal(await page.locator('#navigation .active').textContent(), '功能与菜单');
    assert.equal(await accentCard.count(), 0);
    assert(!requests.slice(menuReads).some(r => ['/model-latency', '/appearance'].includes(r.path)));
    await originInput.fill('https://new.example.test/path');
    await page.getByRole('button', { name: '保存域名', exact: true }).click();
    await page.getByText(/请填写完整源地址/).waitFor();
    assert.equal(await page.locator('.module-card').count(), 7, 'menu settings and feature cards share one page');
    assert.equal(await rankingModule.getByRole('button', { name: '复制链接' }).getAttribute('title'), `复制菜单链接：${publicOrigin}/_helper/features/ranking`, 'a draft never changes published copy targets');
    await originInput.fill('https://new.example.test');
    confirmDialogs = false;
    const leaveDraft = page.waitForEvent('dialog'); await page.locator('#navigation [href="#appearance"]').click();
    assert.match((await leaveDraft).message(), /放弃.*菜单访问地址/);
    assert.equal(await originInput.inputValue(), 'https://new.example.test'); confirmDialogs = true;
    assert.equal(await page.getByRole('button', { name: '同步菜单', exact: true }).isDisabled(), true);
    rejectSave = true; await page.getByRole('button', { name: '保存域名', exact: true }).click(); await page.getByText('访问域名保存失败：此地址不能供用户访问', { exact: true }).waitFor(); assert.equal(await originInput.inputValue(), 'https://new.example.test');
    rejectSave = false; await page.getByRole('button', { name: '保存域名', exact: true }).click(); await page.getByText('访问域名已保存。点击“同步菜单”后才会更新上游入口。', { exact: true }).waitFor(); assert.equal(syncedOrigin, 'https://api.example.test', 'saving origin never silently syncs');
    rejectSync = true; await page.getByRole('button', { name: '同步菜单', exact: true }).click(); await page.getByText('上次同步未得到确认。当前菜单状态未知，请刷新页面核对。', { exact: true }).waitFor(); assert.equal(await page.getByText('上游菜单与已保存的配置一致。', { exact: true }).count(), 0);
    rejectSync = false; await page.getByRole('button', { name: '同步菜单', exact: true }).click(); await page.getByText('菜单已同步，并通过上游回读确认。', { exact: true }).waitFor();
    await page.getByRole('button', { name: '使用 sub2api 地址', exact: true }).click(); assert.equal(await originInput.inputValue(), 'https://api.example.test', 'known sub2api public origin wins over the local Helper host'); assert.equal(publicOrigin, 'https://new.example.test', 'autodetect is a draft, not a write');
    await originInput.fill('https://new.example.test');
    await originInput.fill('https://unsaved.example.test');
    await gotoPage('modules'); await switches.first().waitFor();
    await switches.nth(1).locator('input').check(); await page.getByText('功能状态与上游菜单已确认同步', { exact: true }).waitFor(); assert.equal(modules.pricing, true);
    await page.getByRole('button', { name: '关闭通知', exact: true }).click();
    // Each page chooses where upstream lists it; the reference-price setting rides on the same verified save.
    assert.equal(await originInput.inputValue(), 'https://unsaved.example.test', 'a module save cannot overwrite an unrelated domain draft');
    await originInput.fill(publicOrigin);
    const placements = page.locator('.module-placement');
    assert.deepEqual(await page.locator('.module-card h2').allTextContents(), Object.values(labels));
    assert.equal(await placements.count(), 7);
    assert.deepEqual(await placements.locator('input[value="admin"]:checked').evaluateAll(inputs => inputs.map(input => input.name)), ['module-placement-operations']);
    assert.equal(await catalogModule.locator('.module-option input').getAttribute('aria-label'), '显示参考价');
    const moduleWrite = () => writes.filter(item => item.path.endsWith('/modules') && item.method === 'PUT').at(-1).body;
    await placements.nth(2).locator('input[value="admin"]').check(); await page.getByText('「用户用量排名」已移到管理员端，菜单已同步', { exact: true }).waitFor();
    assert.equal(moduleWrite().visibility.ranking, 'admin'); assert.equal(moduleWrite().pricing, true, 'the save states the whole module configuration');
    assert.deepEqual(modules.visibility, { benchmark: 'user', pricing: 'user', ranking: 'admin', catalog: 'user', operations: 'admin', guide: 'user', polls: 'user' });
    assert.equal(await rankingModule.locator('.module-url').count(), 0, 'ordinary link text stays out of the card');
    assert.equal(await page.locator('.module-placement').nth(2).locator('input[value="admin"]').isChecked(), true);
    const address = publicOrigin + '/_helper/features/ranking';
    const copyLink = rankingModule.getByRole('button', { name: '复制链接', exact: true });
    assert.equal(await copyLink.getAttribute('title'), `复制菜单链接：${address}`);
    await copyLink.click(); await page.getByText('已复制链接', { exact: true }).waitFor();
    assert.equal(await page.evaluate(() => window.copiedText), address);
    assert.equal(await adminSwitch.isChecked(), true, 'older settings include administrators by default');
    const exitRanking = page.waitForEvent('dialog');
    await adminSwitch.uncheck(); await page.getByText('管理员已退出排名与奖励', { exact: true }).waitFor();
    assert.equal((await exitRanking).message(), '确认让管理员退出排名与月度奖励？已冻结的结算不受影响。');
    assert.equal(moduleWrite().ranking_admins, false);
    const beforeCancel = writes.length;
    confirmDialogs = false;
    const publishLedger = page.waitForEvent('dialog');
    await page.locator('input[name=module-placement-operations][value=user]').click();
    assert.match((await publishLedger).message(), /已有和新增流水的备注全文.*成本项名称/);
    assert.equal(modules.visibility.operations, 'admin');
    const enterRanking = page.waitForEvent('dialog');
    await adminSwitch.click();
    assert.equal((await enterRanking).message(), '确认让管理员参与排名与月度奖励？');
    assert.equal(await adminSwitch.isChecked(), false, 'cancelling restores the saved setting');
    assert.equal(writes.length, beforeCancel);
    confirmDialogs = true;
    await adminSwitch.check(); await page.getByText('管理员已参与排名与奖励', { exact: true }).waitFor();
    assert.equal(moduleWrite().ranking_admins, true);
    await page.getByRole('button', { name: '关闭通知', exact: true }).click();
    await catalogModule.locator('.module-option input').uncheck(); await page.getByText('已隐藏参考价', { exact: true }).waitFor();
    assert.equal(modules.catalog_prices, false); assert.equal(moduleWrite().catalog, true, 'hiding prices leaves the page itself online');
    await page.getByRole('button', { name: '关闭通知', exact: true }).click();
    // The rejected change is rolled back. click() drives the interaction without requiring
    // the radio to remain checked after the mock server has already rejected the save.
    rejectModules = true; await page.locator('.module-placement').first().locator('input[value="admin"]').click();
    await page.getByText('上游菜单回读不一致', { exact: true }).first().waitFor(); rejectModules = false;
    assert.equal(await page.locator('.module-placement').first().locator('input[value="user"]').isChecked(), true, 'an unconfirmed save restores the stored placement');
    assert.equal(modules.visibility.benchmark, 'user');

    const guideCard = page.locator('.module-card').filter({ has: page.getByRole('heading', { name: '使用前必读' }) });
    const guideEnabled = guideCard.locator('.module-tools input');
    const publicSwitch = guideCard.getByRole('checkbox', { name: '允许免登录访问' });
    const guideHint = async text => {
      await guideCard.getByRole('button', { name: '免登录访问说明' }).click();
      await guideCard.getByText(text, { exact: true }).waitFor();
      await page.keyboard.press('Escape');
    };
    const openPublic = guideCard.getByRole('link', { name: '在新标签页打开公开指南' });
    const publicCopy = guideCard.getByRole('button', { name: '复制公开链接' });
    const guideAdmin = guideCard.getByRole('radio', { name: '管理员端' });
    const guideUser = guideCard.getByRole('radio', { name: '用户端' });
    assert.equal(await publicSwitch.isDisabled(), true, 'a disabled guide cannot be published');
    await guideEnabled.check(); await page.locator('[data-module=guide] .module-tools input:checked').waitFor(); await page.waitForFunction(() => !document.querySelector('[data-module=guide] .module-option input')?.disabled);
    assert.equal(await publicSwitch.isChecked(), false); assert.equal(await openPublic.count(), 0);
    const beforeConsent = writes.length;
    confirmDialogs = false;
    const consent = page.waitForEvent('dialog'); await publicSwitch.click();
    for (const text of ['免登录', '正文', '截图', '状态页地址']) assert((await consent).message().includes(text));
    assert.equal(await publicSwitch.isChecked(), false); assert.equal(writes.length, beforeConsent);
    confirmDialogs = true; rejectModules = true;
    await publicSwitch.click(); await page.getByText('免登录设置未更新', { exact: true }).waitFor();
    assert.equal(await publicSwitch.isChecked(), false); assert.equal(await openPublic.count(), 0);
    rejectModules = false;
    const beforeGrant = writes.length;
    await publicSwitch.click(); await openPublic.waitFor();
    assert.deepEqual(writes.slice(beforeGrant).map(w => [w.method, w.path, w.body]), [['PUT', '/_helper/api/admin/modules', { guide_public: true }]], 'opt-in never writes an upstream menu');
    await measureSwitches();
    const publicAddress = publicOrigin + '/_helper/guide';
    assert.equal(await openPublic.getAttribute('href'), publicAddress); assert.equal(await openPublic.getAttribute('target'), '_blank');
    assert.deepEqual((await openPublic.getAttribute('rel')).split(' ').sort(), ['noopener', 'noreferrer']);
    assert.equal(await guideCard.getByRole('button', { name: '复制链接', exact: true }).getAttribute('title'), `复制菜单链接：${publicOrigin}/_helper/features/guide`);
    await publicCopy.click(); assert.equal(await page.evaluate(() => window.copiedText), publicAddress);
    await guideButton.click(); await guideEditor.getByText(/免登录访问已开启。保存后/).waitFor();
    await page.keyboard.press('Escape'); await guideEditor.waitFor({ state: 'hidden' });

    // Another administrator revokes access; an ordinary write from this stale console must not regrant it.
    modules.guide_public = false;
    await catalogModule.locator('.module-option input').check(); await page.getByText('已显示参考价', { exact: true }).waitFor();
    assert(!Object.hasOwn(moduleWrite(), 'guide_public')); assert.equal(modules.guide_public, false);
    await guideHint('未开启时，只能从登录后的菜单访问。');
    await publicSwitch.click(); await openPublic.waitFor();
    const moveGuide = page.waitForEvent('dialog'); await guideAdmin.check();
    assert((await moveGuide).message().includes('免登录公开链接也将关闭')); await openPublic.waitFor({ state: 'hidden' });
    await guideHint('先启用本页并将显示位置设为用户端，才能公开。');
    assert.equal(await publicSwitch.isDisabled(), true); assert.equal(modules.guide_public, false);
    await guideUser.check(); await guideHint('未开启时，只能从登录后的菜单访问。');
    assert.equal(await publicSwitch.isChecked(), false, 'returning to user placement does not grant access');
    await publicSwitch.click(); await openPublic.waitFor();
    rejectMenuRead = true; await page.reload(); await page.getByText(/菜单状态读取失败：上游菜单暂不可用/).waitFor();
    assert.equal(await openPublic.getAttribute('href'), publicAddress, 'a verified local link remains available during an upstream menu outage');
    assert.equal(await publicSwitch.isEnabled(), true, 'revocation does not depend on upstream menus');
    await publicSwitch.click(); await page.getByText('已关闭免登录访问', { exact: true }).waitFor();
    assert.deepEqual(moduleWrite(), { guide_public: false }); assert.equal(await publicSwitch.isChecked(), false);
    assert.equal(await openPublic.count(), 0);
    rejectMenuRead = false; await page.reload(); await publicSwitch.waitFor();
    await publicSwitch.click(); await openPublic.waitFor();
    const disableGuide = page.waitForEvent('dialog'); await guideEnabled.uncheck();
    assert((await disableGuide).message().includes('免登录公开链接也将关闭')); await page.waitForFunction(() => document.querySelector('[data-module=guide] .module-option input')?.disabled && !document.querySelector('[data-module=guide] .module-tools input')?.checked && !document.querySelector('[data-module=guide] .module-tools input')?.disabled);
    assert.equal(await publicSwitch.isDisabled(), true); assert.equal(await publicSwitch.isChecked(), false);
    assert.equal(await openPublic.count(), 0); assert(!Object.hasOwn(moduleWrite(), 'guide_public'));
    for (const width of [1024, 768, 390, 320]) {
      await page.setViewportSize({ width, height: 844 });
      await measureSwitches();
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'no page-wide overflow at narrow widths');
      await page.locator('.module-card').last().scrollIntoViewIfNeeded();
      const tabs = await tabStyle();
      assert(tabs.visible && !tabs.clipped, `current tab stays in the scrollport, no truncated labels at ${width}px`);
      if (width <= 390) assert((await nav.boundingBox()).y <= 13, 'sticky navigation remains visible below the connection header');
      assert.equal(await page.getByRole('link', { name: '功能与菜单', exact: true }).getAttribute('aria-current'), 'page');
    }
    await page.evaluate(() => document.documentElement.classList.add('dark')); await page.waitForTimeout(350); assert.equal(await page.locator('.module-card').first().evaluate(node => getComputedStyle(node).backgroundColor), 'rgb(30, 41, 59)'); await page.screenshot({ path: path.join(directory, 'modules-mobile-dark.png'), fullPage: true });
    await page.goto(origin + '/_helper/setup#accounts'); await page.locator('#main th').first().waitFor();
    assert.equal(await page.locator('#main').getAttribute('aria-label'), '账号管理', 'fallback page names the main landmark instead of repeating a title row');
    assert.equal(await page.locator('.helper-subnav').count(), 0, 'no intermediate navigation on a fallback screen');
    const tableStyle = await page.locator('th').first().evaluate(node => { const s = getComputedStyle(node); return { font: s.fontSize, line: s.lineHeight, x: s.paddingLeft, y: s.paddingTop }; });
    assert.deepEqual(tableStyle, { font: '14px', line: '20px', x: '20px', y: '16px' }, 'native TablePageLayout.vue admin cell typography and spacing');
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    // Every tab is named by the navigation only: no title row and no page-level refresh button.
    for (const [hash, ready] of [['rules', '#rules-users'], ['schedules', '#rules-schedules'], ['modules', '.module-grid'], ['menu', '[name=public_origin]'], ['appearance', '#system-accent'], ['latency', '#system-latency'], ['analytics', '.helper-gallery-admin-catalog'], ['rewards', '#main .metric-ranking'], ['settlements', '#rewards-settlements'], ['operations', '.helper-ops .ov-table'], ['system', '.detail-grid']]) {
      await page.goto(`${origin}/_helper/setup#${hash}`); await page.locator(ready).waitFor();
      if (['rules', 'analytics'].includes(hash)) await checkPhoneWidth(hash);
      const tab = (await page.locator('#navigation .nav-item[aria-current="page"]').textContent()).trim();
      assert.equal(await page.locator('.page-head, #main h1').count(), 0, `${hash} renders no page-head`);
      assert.equal(await page.locator('#main').getAttribute('aria-label'), tab, `${hash} names the main landmark after its tab`);
      // The gallery keeps its own 「刷新分组」 action; only the page-level refresh goes with the page-head.
      assert.equal(await page.locator('#main').getByRole('button', { name: /^(刷新|刷新状态|刷新核对)$/ }).count(), 0, `${hash} has no page-level refresh button`);
    }
    async function checkPhoneWidth(label) {
      const previous = page.viewportSize();
      for (const width of [320, 390]) {
        await page.setViewportSize({ width, height: 844 });
        assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `${label}: page overflows at ${width}px`);
        assert(await page.locator('dialog[open]').evaluateAll(ds => ds.every(d => d.scrollWidth <= d.clientWidth)), `${label}: dialog overflows at ${width}px`);
      }
      await page.setViewportSize(previous);
    }
    await gotoPage('compatibility');
    const updatePolicy = page.getByRole('checkbox', { name: '跳过自动检查更新' });
    assert.equal(await updatePolicy.isChecked(), false);
    const beforePolicy = writes.length;
    await updatePolicy.check();
    await page.getByText('已保存跳过自动检查的设置，原站需另行接入入口规则', { exact: true }).waitFor();
    assert.deepEqual(writes.slice(beforePolicy).map(w => [w.path, w.body]), [['/_helper/api/admin/compatibility/update-policy', { skip_automatic: true }]]);
    const beforeSystem = requests.length;
    let releaseCounts;
    const countsBlocked = new Promise(resolve => { releaseCounts = resolve; });
    await page.route('**/_helper/api/admin/accounts', async route => { await countsBlocked; await route.continue(); }, { times: 1 });
    await page.reload();
    await page.getByText('本次已跳过', { exact: true }).waitFor();
    assert.equal(await updatePolicy.isChecked(), true);
    await gotoPage('system'); await page.locator('.detail-grid').waitFor();
    assert.equal(await page.locator('.stats-grid .stat-value').first().textContent(), '…');
    assert(!requests.slice(beforeSystem).some(r => r.path === '/modules'));
    releaseCounts();
    await page.waitForFunction(() => document.querySelector('.stats-grid .stat-value')?.textContent === '2');
    const facts = page.locator('.detail-grid');
    assert.deepEqual(await facts.locator('dt').allTextContents(), ['服务地址', '默认时区', '邮件服务', '外链域名', '版本', '调度引擎']);
    assert.deepEqual(await facts.locator('dd').allTextContents(), ['https://api.example.test', 'America/New_York', '已配置 使用 Helper 环境变量', publicOrigin, 'fixture', '运行中']);
    const viewport = page.viewportSize(), measure = () => facts.evaluate(node => ({ columns: getComputedStyle(node).gridTemplateColumns.split(' ').length, height: node.getBoundingClientRect().height }));
    await page.setViewportSize({ width: 1280, height: 1000 });
    const compact = await measure();
    assert(compact.columns === 3 && compact.height < 140, `runtime facts sit in a compact grid instead of six stacked rows: ${JSON.stringify(compact)}`);
    await page.screenshot({ path: path.join(directory, 'system-compact-facts.png'), fullPage: true });
    await page.setViewportSize({ width: 390, height: 844 });
    const narrow = await measure();
    assert(narrow.columns === 2 && narrow.height < 260, `runtime facts reflow to two columns on a phone: ${JSON.stringify(narrow)}`);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'compact facts never widen the page');
    await page.setViewportSize(viewport);
    // SMTP and audit are separate now. Cancel a tab change without losing the password draft.
    const systemViewport = page.viewportSize();
    assert.equal(await page.locator('#system-mail').count(), 0);
    assert.equal(await page.locator('#system-compatibility,#system-audit,#system-latency,#system-fallback').count(), 4);
    assert(!requests.slice(beforeSystem).some(r => r.path === '/model-latency'));
    assert.equal(await page.locator('main .helper-subtab').count(), 0);
    await gotoPage('smtp');
    await page.locator('#system-mail').waitFor();
    assert.equal(await page.locator('#navigation .active').textContent(), '用户运营');
    assert.equal(await page.locator('#main > .console-block').count(), 4);
    const smtpDraft = page.locator('#system-mail').getByLabel('SMTP 密码', { exact: true });
    await smtpDraft.fill('fixture unsaved draft');
    confirmDialogs = false;
    await gotoPage('automations'); assert.equal(await smtpDraft.inputValue(), 'fixture unsaved draft');
    const leaveMail = page.waitForEvent('dialog'); await page.locator('#navigation [href="#system"]').click();
    assert.match((await leaveMail).message(), /邮件服务密码/); assert.equal(await smtpDraft.inputValue(), 'fixture unsaved draft');
    confirmDialogs = true;
    await gotoPage('compatibility'); await page.locator('#system-audit tbody tr').first().waitFor();
    await updatePolicy.uncheck(); await page.getByText('已恢复自动检查', { exact: true }).waitFor();
    await checkPhoneWidth('兼容性与审计');
    assert.equal(await page.locator('#system-mail').count(), 0);
    assert.equal(await page.locator('#system-latency').count(), 1);
    const policyHandle = await updatePolicy.elementHandle();
    const auditSection = page.locator('#system-audit');
    const auditRows = auditSection.locator('tbody tr');
    assert.equal(await auditRows.count(), 20, 'the first audit page shows twenty rows');
    await auditSection.getByText('显示第 1 到 20 条，共 25 条', { exact: true }).waitFor();
    assert.equal(await auditSection.getByRole('button', { name: '上一页', exact: true }).isDisabled(), true);
    assert.equal(await auditSection.locator('.table-page-nav [aria-current="page"]').textContent(), '1');
    assert.equal(await auditSection.locator('.card-header p').textContent(), '共 25 条记录');
    // A new audit entry arrives while the admin is on page 1: page 2 anchors on max_id=25 and never duplicates row 6.
    const page1Targets = await auditRows.locator('td:nth-child(3)').allTextContents();
    auditEntries.unshift({ id: 26, at: '2026-11-02T08:00:00Z', action: 'engine.tick', target: 'live-26', status: 'ok', detail: '并发新增记录' });
    requests.length = 0;
    await auditSection.getByRole('button', { name: '下一页', exact: true }).click();
    await auditSection.getByText('显示第 21 到 25 条，共 25 条', { exact: true }).waitFor();
    assert.deepEqual(requests.map(item => item.method + ' ' + item.path + item.search), ['GET /audit?page=2&page_size=20&max_id=25'], 'paging the audit log reads only its own anchored endpoint');
    assert.equal(await auditRows.count(), 5, 'the last audit page shows the remaining rows');
    const page2Targets = await auditRows.locator('td:nth-child(3)').allTextContents();
    assert.equal(page2Targets.some(target => page1Targets.includes(target)), false, 'concurrent head inserts never duplicate rows onto page 2');
    assert(await policyHandle.evaluate(node => node.isConnected), 'audit changes leave the compatibility setting in place');
    // Remove the transient entry so the remaining assertions see the original 25-row fixture cleanly.
    auditEntries.shift();
    // Changing page size resets to page 1; even if another page turn fires before that request finishes,
    // the newly chosen page size is preserved rather than silently reverted to 20.
    let releaseAudit;
    auditGate = new Promise(resolve => { releaseAudit = resolve; });
    await auditSection.getByRole('combobox', { name: '每页条数' }).selectOption('10');
    await auditSection.locator('.audit-pager.is-loading').waitFor();
    await auditSection.locator('.table-page-nav button[data-page="2"]').dispatchEvent('click');
    releaseAudit();
    await auditSection.getByText('显示第 11 到 20 条，共 25 条', { exact: true }).waitFor();
    assert.equal(await auditSection.getByRole('combobox', { name: '每页条数' }).inputValue(), '10', 'mid-flight turn preserves the newly selected page size');
    assert.equal(requests.at(-1).search, '?page=2&page_size=10&max_id=25', 'the mid-flight turn uses size 10, not stale 20');
    await auditSection.locator('.table-page-nav button[data-page="1"]').click();
    await auditSection.getByText('显示第 1 到 10 条，共 25 条', { exact: true }).waitFor();
    assert.equal(await auditRows.count(), 10);
    assert.equal(await auditSection.locator('.table-page-nav button[data-page]').count(), 3, 'ten rows a page shows three page numbers');
    assert(await policyHandle.evaluate(node => node.isConnected), 'audit changes leave the compatibility setting in place');
    // A failed turn is stated inside the audit card alone with an in-place retry: the pager hides rather
    // than disagreeing with stale rows, and clicking 重试 recovers the page without losing the SMTP draft.
    failAudit = true;
    requests.length = 0;
    await auditSection.getByRole('button', { name: '下一页', exact: true }).click();
    await auditSection.getByText('执行记录读取失败：执行记录暂不可用', { exact: true }).waitFor();
    assert.equal(await auditSection.locator('.table-pagination').count(), 0, 'a failed turn hides the pager');
    assert(await policyHandle.evaluate(node => node.isConnected), 'audit changes leave the compatibility setting in place');
    failAudit = false;
    requests.length = 0;
    await auditSection.getByRole('button', { name: '重试', exact: true }).click();
    await auditSection.getByText('显示第 11 到 20 条，共 25 条', { exact: true }).waitFor();
    assert.deepEqual(requests.map(item => item.method + ' ' + item.path + item.search), ['GET /audit?page=2&page_size=10&max_id=25'], 'in-place retry replays only the failed audit page');
    assert(await policyHandle.evaluate(node => node.isConnected), 'audit changes leave the compatibility setting in place');
    // Archiving moves the confirmed snapshot range into the archived view with exact counts in the
    // dialog; a record written mid-confirmation stays current, and the SMTP draft survives it all.
    auditEntries.unshift({ id: 26, at: '2026-11-02T08:30:00Z', action: 'engine.tick', target: 'live-26', status: 'ok', detail: '归档确认期间新增' });
    const dialogMessages = [];
    const captureDialog = dialog => dialogMessages.push(dialog.message());
    page.on('dialog', captureDialog);
    requests.length = 0;
    const writesBeforeArchive = writes.length;
    await auditSection.getByRole('button', { name: '归档当前记录', exact: true }).click();
    await page.getByText('已归档 25 条执行记录', { exact: true }).waitFor();
    page.off('dialog', captureDialog);
    assert.equal(dialogMessages.length, 1, 'archiving asks exactly once');
    assert(dialogMessages[0].includes('范围：本实例全部记录中截至当前已读取快照的 25 条（含失败 3 条、警告 1 条）'), `the dialog quotes exact instance-wide counts: ${dialogMessages[0]}`);
    assert(dialogMessages[0].includes('归档不删除任何记录、不释放磁盘空间，仍遵循约 10000 条的滚动保留，不是永久备份'), 'the dialog states the retention limit');
    assert(dialogMessages[0].includes('确认期间新产生的记录保留在「当前」'), 'the dialog states concurrent records stay current');
    assert.deepEqual(requests.map(item => item.method + ' ' + item.path + item.search), [
      'GET /audit/archive/preview?max_id=25',
      'POST /audit/archive',
      'GET /audit?page=1&page_size=10',
    ], 'archiving previews, posts and repaints only the audit card');
    assert.deepEqual(writes.slice(writesBeforeArchive).map(item => [item.method, item.path, item.body]), [['POST', '/_helper/api/admin/audit/archive', { max_id: 25, pending: 25, failed: 3, warning: 1 }]], 'the post repeats the confirmed snapshot counts');
    await auditSection.getByText('显示第 1 到 1 条，共 1 条', { exact: true }).waitFor();
    assert.equal(await auditRows.count(), 1, 'only the record written mid-confirmation stays current');
    assert.equal((await auditRows.locator('td:nth-child(3)').allTextContents())[0], 'live-26');
    assert.equal(await auditSection.locator('.card-header p').textContent(), '共 1 条记录');
    assert.equal(await auditSection.getByRole('button', { name: '归档当前记录', exact: true }).isDisabled(), false, 'the new current record can itself be archived in a later pass');
    // The archived view pages independently and nothing is lost; switching back is always possible.
    requests.length = 0;
    await auditSection.getByLabel('记录范围', { exact: true }).selectOption('archived');
    await auditSection.getByText('显示第 1 到 10 条，共 25 条', { exact: true }).waitFor();
    assert.deepEqual(requests.map(item => item.method + ' ' + item.path + item.search), ['GET /audit?page=1&page_size=10&archived=true'], 'the archived view reads its own scope');
    assert.equal(await auditRows.count(), 10);
    assert((await auditRows.locator('td:nth-child(3)').allTextContents()).includes('100'), 'archived rows are the confirmed range');
    assert.equal(await auditSection.locator('.card-header p').textContent(), '共 25 条已归档记录');
    assert.equal(await auditSection.getByRole('button', { name: '归档当前记录', exact: true }).isVisible(), false, 'the archived view cannot be archived again');
    assert.equal(await auditSection.getByLabel('记录范围', { exact: true }).inputValue(), 'archived');
    await auditSection.locator('.table-page-nav button[data-page="3"]').click();
    await auditSection.getByText('显示第 21 到 25 条，共 25 条', { exact: true }).waitFor();
    assert.equal(await auditRows.count(), 5, 'the archived view paginates the full archived range');
    assert(await policyHandle.evaluate(node => node.isConnected), 'audit changes leave the compatibility setting in place');
    requests.length = 0;
    await auditSection.getByLabel('记录范围', { exact: true }).selectOption('current');
    await auditSection.getByText('显示第 1 到 1 条，共 1 条', { exact: true }).waitFor();
    assert.deepEqual(requests.map(item => item.method + ' ' + item.path + item.search), ['GET /audit?page=1&page_size=10'], 'switching back reads the current scope fresh');
    auditEntries.shift();
    auditBoundary = 0;
    // Legacy hash anchors still resolve to their sections on the system page.
    for (const [hash, anchor] of [['audit', 'system-audit'], ['compatibility', 'system-compatibility']]) {
      await page.goto(`${origin}/_helper/setup#${hash}`);
      await page.locator(`#${anchor} .card`).waitFor();
      assert.equal(await page.locator('#navigation .nav-item[aria-current="page"]').textContent(), '运行与系统', `#${hash} resolves to the system tab`);
      assert.equal(await page.locator(`#${anchor}`).count(), 1);
    }
    await page.setViewportSize(systemViewport);
    await page.goto(origin + '/_helper/setup#smtp');
    await page.locator('#system-mail .pill').first().waitFor();
    const mail = page.locator('#system-mail');
    const secret = mail.getByLabel('SMTP 密码', { exact: true });
    const saveMail = mail.getByRole('button', { name: '保存并测试连接' });
    const clearMail = mail.getByRole('button', { name: '清除', exact: true });
    const feedback = mail.getByRole('status');
    assert.equal(await mail.locator('.pill.green').textContent(), '已配置');
    await mail.getByText('使用 Helper 环境变量', { exact: true }).waitFor();
    assert.equal(await clearMail.isVisible(), false, 'legacy settings do not imply a saved secret');
    const smtpWrites = () => writes.filter(w => w.path.includes('/smtp-settings')).map(w => [w.method, w.path.slice('/_helper/api/admin'.length), w.body]);
    const testOnly = ['POST', '/smtp-settings/test', undefined];
    await saveMail.click(); await feedback.getByText('连接成功', { exact: true }).waitFor();
    assert.deepEqual(smtpWrites(), [testOnly], 'an empty input only tests the configuration in effect, even without a saved secret');
    legacyMail = false;
    await page.reload();
    for (const hash of ['rules', 'automations', 'users']) {
      await page.goto(`${origin}/_helper/setup#${hash}`);
      const warning = page.locator('.notice.warning').filter({ hasText: '邮件服务尚未就绪' }).filter({ hasText: missingSecret });
      const link = warning.getByRole('link', { name: '去配置', exact: true });
      await link.waitFor(); assert.equal(await link.getAttribute('href'), '#smtp');
      await link.click(); await mail.locator('.pill.amber').waitFor();
    }
    assert.equal(await mail.locator('.pill.amber').textContent(), '未配置');
    await mail.getByText(missingSecret, { exact: true }).waitFor();
    await gotoPage('system'); await facts.getByText(missingSecret, { exact: true }).waitFor(); await gotoPage('smtp'); await secret.waitFor();
    assert.deepEqual(await secret.evaluate(node => [node.type, node.autocomplete, node.spellcheck, node.placeholder]), ['password', 'new-password', false, '输入 sub2api 后台使用的 SMTP 密码']);
    const fixtureSecret = 'fixture-only mail value';
    rejectSmtpSave = true; await secret.fill(fixtureSecret); await saveMail.click();
    await feedback.getByText('暂时无法读取 sub2api 的设置，邮件暂不可用', { exact: true }).waitFor();
    const putSecret = ['PUT', '/smtp-settings', { password: fixtureSecret }];
    assert.deepEqual(smtpWrites(), [testOnly, putSecret], 'a rejected save never tests');
    assert(!(await page.locator('body').textContent()).includes(fixtureSecret));
    rejectSmtpSave = false; await saveMail.click(); await feedback.getByText('连接成功', { exact: true }).waitFor();
    assert.deepEqual(smtpWrites(), [testOnly, putSecret, putSecret, testOnly]);
    assert.equal(await secret.inputValue(), ''); assert.equal(await secret.getAttribute('placeholder'), '已保存，留空保持不变');
    await gotoPage('system'); await facts.getByText('跟随 sub2api 的 SMTP 设置', { exact: true }).waitFor(); await gotoPage('smtp'); await secret.waitFor();
    assert.equal(await mail.locator('.pill.green').textContent(), '已配置');
    await clearMail.waitFor();
    failSmtpTest = true; await saveMail.click(); await feedback.getByText('SMTP 账号或密码不正确', { exact: true }).waitFor();
    assert.deepEqual(smtpWrites(), [testOnly, putSecret, putSecret, testOnly, testOnly], 'an empty input only tests the saved secret');
    assert(!(await page.locator('body').textContent()).includes(fixtureSecret));
    await clearMail.click(); await mail.locator('.pill.amber').waitFor();
    assert.deepEqual(smtpWrites().at(-1), ['DELETE', '/smtp-settings', undefined]);
    assert.equal(await clearMail.isVisible(), false); await mail.getByText(missingSecret, { exact: true }).waitFor();
    // A no-login account reports ready without a saved secret.
    noLogin = true; failSmtpTest = false;
    await page.reload(); await mail.locator('.pill.green').waitFor();
    assert.equal(await secret.getAttribute('placeholder'), '输入 sub2api 后台使用的 SMTP 密码');
    assert.equal(await clearMail.isVisible(), false);
    await saveMail.click(); await feedback.getByText('连接成功', { exact: true }).waitFor();
    assert.equal(smtpWrites().at(-1)[0], 'POST', 'a server that needs no login is tested without saving anything');
    noLogin = false;
    // A page that finishes after the user moved on must neither replace nor rename the page on screen.
    await page.goto(origin + '/_helper/setup#rules'); await page.locator('#rules-users').waitFor();
    holdCompatibility = true;
    await page.goto(origin + '/_helper/setup#compatibility');
    await page.locator('#main [data-block="compatibility"] > .loading').waitFor();
    for (let tries = 0; !pendingCompatibility.length && tries < 200; tries++) await new Promise(resolve => setTimeout(resolve, 10));
    assert.equal(pendingCompatibility.length, 1, 'the slow page is waiting on its held request');
    await page.goto(origin + '/_helper/setup#analytics'); await page.locator('.helper-gallery-admin-catalog').waitFor();
    holdCompatibility = false;
    for (const response of pendingCompatibility.splice(0)) { response.writeHead(200, { 'Content-Type': 'application/json' }); response.end('{}'); }
    await page.waitForLoadState('networkidle');
    assert.equal(await page.locator('.helper-gallery-admin-catalog').count(), 1, 'late page never replaces the current one');
    assert.equal(await page.locator('#main .detail-grid').count(), 0);
    assert.equal(await page.locator('#main').getAttribute('aria-label'), '智商检测', 'late page never renames the current one');
    const schedulesSection = page.locator('#rules-schedules');
    const usersSection = page.locator('#rules-users');
    const automationsSection = page.locator('#rules-automations');
    await expectSection('schedules', '#rules-schedules');
    await schedulesSection.getByRole('heading', { name: '启停时段规则', exact: true }).waitFor();
    await schedulesSection.getByText('还没有启停时段规则', { exact: true }).waitFor();
    const campaignDraft = page.locator('[data-group-mode=campaign] [name=name]');
    await campaignDraft.fill('保留营销草稿');
    await schedulesSection.getByRole('button', { name: /新建调度/ }).click();
    const dialog = page.locator('#editor'); await dialog.waitFor(); const modalPadding = await dialog.locator('.dialog-header').evaluate(node => getComputedStyle(node).paddingLeft); assert.equal(modalPadding, '16px'); assert.equal(await dialog.locator('h2').evaluate(node => getComputedStyle(node).fontSize), '18px');
    assert.equal(await dialog.locator('details.more-settings').evaluate(node => node.open), false, 'schedule more-settings collapsed by default');
    await dialog.locator('input[name="account_ids"][value="1"]').check();
    assert.equal(await dialog.locator('[data-schedule-summary]').textContent(), '跨夜免费额度账号 每天 23:00 开启、次日 09:00 关闭（America/New_York）');
    await dialog.getByRole('button', { name: '保存', exact: true }).click();
    await schedulesSection.getByText('跨夜免费额度账号 23:00-09:00', { exact: true }).waitFor();
    assert.equal(await campaignDraft.inputValue(), '保留营销草稿', 'saving a schedule preserves a campaign draft');
    assert.deepEqual(schedules[0], { id: '1', name: '跨夜免费额度账号 23:00-09:00', start: '23:00', end: '09:00', timezone: 'America/New_York', account_ids: [1], weekdays: [0, 1, 2, 3, 4, 5, 6], enabled: true }, 'new schedule uses configured default timezone');
    schedules[0] = { id: '1', name: '旧自定义跨夜计划', start: '23:00', end: '09:00', timezone: 'Europe/London', account_ids: [1, 99], weekdays: [0, 2, 4], enabled: true };
    await page.reload();
    await schedulesSection.getByText('旧自定义跨夜计划', { exact: true }).waitFor();
    await schedulesSection.getByRole('button', { name: '编辑', exact: true }).click();
    await dialog.locator('[data-schedule-summary]').waitFor();
    assert.equal(await dialog.locator('details.more-settings').evaluate(node => node.open), false, 'legacy schedule edit keeps more-settings collapsed');
    assert.equal(await dialog.locator('[data-schedule-summary]').textContent(), '跨夜免费额度账号 等 2 个账号 周一、周三、周五 23:00 开启、次日 09:00 关闭（Europe/London）');
    await dialog.locator('input[name="end"]').fill('08:30');
    await dialog.getByRole('button', { name: '保存', exact: true }).click();
    await schedulesSection.getByText('旧自定义跨夜计划', { exact: true }).waitFor();
    assert.deepEqual(schedules[0], { id: '1', name: '旧自定义跨夜计划', start: '23:00', end: '08:30', timezone: 'Europe/London', account_ids: [1, 99], weekdays: [0, 2, 4], enabled: true }, 'collapsed save preserves legacy name, weekdays, third timezone, and unreturned account_id');
    await schedulesSection.locator('table .helper-switch input').first().uncheck();
    await page.getByText('规则已暂停', { exact: true }).waitFor();
    assert.equal(schedules[0].enabled, false);
    await schedulesSection.locator('table .helper-switch input').first().check();
    await page.getByText('规则已启用', { exact: true }).waitFor();
    assert.equal(schedules[0].enabled, true);

    // All four cards are on the same page, and a bookmark never remounts sibling drafts.
    const exchange = page.locator('#schedules-subscription-exchange');
    await exchange.getByRole('heading', { name: '余额兑换订阅' }).waitFor();
    await exchange.getByText(/HELPER_NATIVE_UI=true/).waitFor();
    await exchange.getByRole('heading', { name: '兑换与核对记录' }).waitFor();
    assert.deepEqual(await page.locator('#main .card-header h2').allTextContents(), ['启停时段规则', '营销活动', '分组描述同步', '余额兑换订阅']);
    await gotoPage('subscription-exchange');
    assert.equal(await page.locator('#navigation .active').textContent(), '账号与分组');
    await exchange.getByRole('checkbox', { name: '启用自助余额兑换订阅' }).check();
    await exchange.getByRole('button', { name: '新增套餐' }).click();
    const offer = exchange.locator('.exchange-offer');
    const groupChoice = offer.locator('[name=group_id]');
    assert.deepEqual(await groupChoice.locator('option').allTextContents(), ['请选择订阅分组', '订阅 A · openai · 日 $5 / 周 $20 / 月 $60']);
    await groupChoice.selectOption('18');
    await offer.locator('[name=title]').fill('月卡');
    await offer.locator('[name=description]').fill('有效期内按日限额');
    await offer.locator('[name=validity_days]').fill('31');
    await offer.locator('[name=price]').fill('12.50');
    confirmDialogs = false;
    const leaveExchange = page.waitForEvent('dialog');
    await page.locator('#navigation [href="#rules"]').click();
    assert.match((await leaveExchange).message(), /余额兑换订阅/);
    confirmDialogs = true;
    await checkPhoneWidth('subscription exchange draft');
    await campaignDraft.fill('营销草稿仍保留');
    const syncDraft = page.locator('[data-group-mode=sync] [name=mode]');
    await syncDraft.selectOption('mirror');
    const beforeExchange = requests.length;
    const exchangeSave = exchange.getByRole('button', { name: '保存套餐配置' });
    await exchangeSave.click(); await page.getByText('套餐配置已保存', { exact: true }).waitFor();
    const newOffer = { group_id: 18, title: '月卡', description: '有效期内按日限额', validity_days: 31, price: '12.50', enabled: true };
    const offerWrites = () => writes.filter(w => w.path === '/_helper/api/admin/subscription-exchange' && w.method === 'PUT');
    assert.deepEqual(offerWrites().at(-1).body, { enabled: true, offers: [newOffer] });
    await offer.locator('[name=title]').fill('未提交的套餐草稿');
    const order = exchange.getByRole('row').filter({ hasText: 'ab1234' });
    assert.deepEqual(await order.getByRole('button').allTextContents(), ['复用原码补发', '标记已人工核对']);
    await order.getByText('扣款结果不确定').waitFor();
    await order.getByRole('button', { name: '标记已人工核对' }).click();
    assert.equal(await dialog.locator('[name=confirm_deducted]').count(), 0, 'marking resolved does not assert a debit');
    await dialog.getByRole('button', { name: '取消' }).click();
    await order.getByRole('button', { name: '复用原码补发' }).click();
    await dialog.locator('[name=note]').fill('已核对原站余额历史');
    const confirmExchange = dialog.getByRole('button', { name: '确认处理' });
    await confirmExchange.click();
    assert(!writes.some(w => w.path.endsWith('/reconcile')), 'a debit must be verified before retrying a grant');
    await dialog.getByRole('checkbox', { name: '我已在原站用户余额历史中核实该笔扣款已发生' }).check();
    await confirmExchange.click(); await dialog.waitFor({ state: 'hidden' });
    await order.getByText('已完成', { exact: true }).waitFor();
    assert.equal(await order.getByRole('button').count(), 0);
    assert.deepEqual(writes.filter(w => w.path.endsWith('/reconcile')).map(w => [w.method, w.path, w.body]),
      [['POST', '/_helper/api/admin/subscription-exchange/orders/ab1234/reconcile', { action: 'retry_grant', note: '已核对原站余额历史', confirm_deducted: true }]]);
    assert.equal(await offer.locator('[name=title]').inputValue(), '未提交的套餐草稿');
    await offer.getByRole('checkbox', { name: '启用套餐' }).uncheck();
    const secondSave = page.waitForResponse(r => r.url().endsWith('/subscription-exchange') && r.request().method() === 'PUT');
    await exchangeSave.click(); await secondSave;
    assert.deepEqual(offerWrites().at(-1).body.offers, [{ ...newOffer, id: 'offer-1', title: '未提交的套餐草稿', enabled: false }], 'editing keeps the server ID, not read-only metadata');
    assert.equal(await campaignDraft.inputValue(), '营销草稿仍保留');
    assert.equal(await syncDraft.inputValue(), 'mirror');
    assert(!requests.slice(beforeExchange).some(r => ['/status', '/group-ops', '/schedules'].includes(r.path)), 'exchange never reloads adjacent sections');
    nativeUI = true;
    await page.reload(); await exchangeSave.waitFor();
    assert.equal(await exchange.getByText(/HELPER_NATIVE_UI=true/).count(), 0);
    nativeUI = false;

    // Idle reminders and reward/mark rules share a tab, but not a save path.
    const reminderRulesCard = page.locator('#main .card').filter({ has: page.getByRole('heading', { name: '闲置用户提醒规则', exact: true }) });
    requests.length = 0;
    await expectSection('automations', '#rules-automations'); await reminderRulesCard.getByText('旧闲置提醒规则', { exact: true }).waitFor();
    await automationsSection.waitFor();
    await page.locator('#mail-history-card').waitFor(); await page.locator('#rules-users').waitFor();
    assert(requests.some(r => r.path === '/email-templates') && requests.some(r => r.path === '/mail-history'));
    await reminderRulesCard.getByRole('button', { name: '编辑', exact: true }).first().click();
    assert.equal(await dialog.locator('details.more-settings').evaluate(node => node.open), false);
    // A plain form checkbox must never borrow the small pill .switch track: it should read as one
    // normal-width line next to its caption, and write nothing to the server until Save is clicked.
    assert.equal(await dialog.locator('label.switch').count(), 0, 'no form checkbox borrows the switch-track pill');
    const checkRow = dialog.locator('label.check-row:has(input[name="disable_after_email"])');
    const writesBeforeToggle = writes.length;
    const rowGeometry = await checkRow.evaluate(label => {
      const box = label.getBoundingClientRect(), style = getComputedStyle(label);
      const range = document.createRange(); range.selectNodeContents(label.lastChild);
      return { width: box.width, radius: style.borderRadius, lines: Math.round(range.getBoundingClientRect().height / parseFloat(style.lineHeight)) };
    });
    assert(rowGeometry.width > 150, `checkbox row should fit its caption on one line, not be squeezed into the 44px switch-track pill, got ${rowGeometry.width}`);
    assert.equal(rowGeometry.radius, '0px', 'not shaped like the switch-track pill');
    assert.equal(rowGeometry.lines, 1, 'caption stays on one line instead of wrapping character by character');
    await dialog.locator('input[name="days"]').fill('45');
    await dialog.locator('input[name="disable_after_email"]').check();
    assert.equal(writes.length, writesBeforeToggle, 'a form checkbox writes nothing until Save');
    await dialog.getByRole('button', { name: '保存', exact: true }).click();
    await reminderRulesCard.getByText('超过 45 天未使用', { exact: true }).waitFor();
    assert.equal(rules[0].name, '旧闲置提醒规则');
    assert.equal(rules[0].days, 45);
    assert.equal(rules[0].disable_after_email, true);
    await expectSection('rules', '#rules-users');
    await page.locator('#mail-history-card').waitFor();
    assert.equal(await reminderRulesCard.count(), 1);
    await usersSection.getByRole('button', { name: '新建邮件模板', exact: true }).click();
    await dialog.locator('input[name="name"]').fill('节假日维护模板');
    await dialog.locator('input[name="subject"]').fill('维护通知 · {username}');
    await dialog.locator('textarea[name="body"]').fill('您好 {username}，系统将在晚间维护。');
    assert.equal(await dialog.locator('select[name="color"]').inputValue(), 'gray', 'a template defaults to gray');
    assert.deepEqual(await dialog.locator('select[name="color"] option').allTextContents(), ['灰色', '黄色', '绿色', '红色', '蓝色']);
    await dialog.locator('select[name="color"]').selectOption('green');
    await dialog.getByRole('button', { name: '保存', exact: true }).click();
    await usersSection.getByText('节假日维护模板', { exact: true }).waitFor();
    assert.equal(emailTemplates.length, 2);
    assert.equal(emailTemplates[1].color, 'green');
    const builtInRow = usersSection.getByRole('listitem').filter({ has: page.getByText('内置', { exact: true }) });
    assert.equal(await builtInRow.getByRole('button', { name: '删除' }).count(), 0);
    await builtInRow.getByRole('button', { name: '编辑', exact: true }).click();
    await dialog.locator('input[name=name]').fill('夜间维护');
    await dialog.locator('textarea[name=body]').fill('您好 {username}，将在夜间维护。');
    await dialog.getByRole('button', { name: '保存', exact: true }).click();
    await builtInRow.getByText('夜间维护', { exact: true }).waitFor();
    assert.equal(emailTemplates[0].body, '您好 {username}，将在夜间维护。');
    await builtInRow.getByRole('button', { name: '恢复默认', exact: true }).click();
    await builtInRow.getByText('服务维护通知', { exact: true }).waitFor();
    assert.deepEqual(emailTemplates[0], builtin);
    assert.equal(await usersSection.locator('.tone-swatch[data-tone="green"]').count(), 1, 'the template list shows its colour');
    assert.equal(await usersSection.getByRole('listitem').filter({ hasText: '节假日维护模板' }).getByText('绿色', { exact: true }).count(), 1);

    const reminderTitle = dialog.getByRole('heading', { name: '测试提醒', exact: true });
    const reminderSend = dialog.getByRole('button', { name: '发送测试提醒', exact: true });
    const reminderRule = dialog.getByRole('combobox', { name: '规则', exact: true });
    const reminderUser = dialog.getByRole('combobox', { name: '用户', exact: true });
    const userRow = name => page.locator('#main tbody tr').filter({ has: page.getByText(name, { exact: true }) });
    const combinedReads = () => requests.filter(r => r.method === 'GET' && r.path === '/users' && r.search.includes('with_marks=true'));
    const nextCombinedRead = () => page.waitForResponse(response => response.url().includes('/users?with_marks=true'));
    // A response's arrival only means the headers came back: the row repaint lands after the body is
    // read and adopted, so the DOM assertions below poll the rows themselves instead of assuming the
    // paint already happened (a stale identical toast must never pass for a repaint that has not run).
    const untilDom = async (check, message) => {
      for (let tries = 0; tries < 100; tries++) { if (await check()) return; await new Promise(resolve => setTimeout(resolve, 25)); }
      assert.fail(message);
    };
    // A failed initial read of the combined list is one page error with an in-place retry, never a
    // half-drawn table. Recovering through the retry leaves the whole list intact.
    failCombined = true;
    await page.goto(origin + '/_helper/setup#users');
    await page.locator('#main').getByText('用户列表暂时不可用', { exact: true }).waitFor();
    assert.equal(await page.locator('#main tbody tr').count(), 0, 'a failed list read draws no rows');
    failCombined = false;
    await page.locator('#main').getByRole('button', { name: '重试', exact: true }).click();
    await page.locator('#main').getByText('共 7 位用户', { exact: true }).waitFor();
    const readsBeforeUsers = combinedReads().length; // the mail-warning detour and the retry opened this page already
    await page.goto(origin + '/_helper/setup#automations');
    await reminderRulesCard.getByText('旧闲置提醒规则', { exact: true }).waitFor();
    await page.goto(origin + '/_helper/setup#users');
    const firstUser = userRow('first@example.test'), secondUser = userRow('second@example.test');
    const idleUser = userRow('idle@example.test'), manualUser = userRow('manual@example.test');
    const lowUser = userRow('low@example.test'), bothUser = userRow('both@example.test');
    await firstUser.locator('.pill.amber').getByText(/已发测试提醒 · /).waitFor();
    await idleUser.locator('.pill.amber').getByText(/已发闲置提醒 · /).waitFor();
    await manualUser.locator('.pill').getByText(/已发邮件 · /).waitFor();
    await page.locator('#main').getByText('共 7 位用户', { exact: true }).waitFor();
    // The list reads the rows, the reminder marks and the live balance marks in one combined request:
    // never one API call per user, and never the three separate reads of before.
    assert.deepEqual(combinedReads().length, readsBeforeUsers + 1, 'the user list loads in a single combined read');
    assert.equal(requests.filter(r => /^\/users\/\d+$/.test(r.path)).length, 0, 'no per-user API read on the list');
    assert.equal(requests.filter(r => r.path === '/mail-summaries' || r.path === '/reminder-marks').length, 0, 'the list no longer asks the separate mark endpoints');
    assert.equal(requests.filter(r => r.path === '/users' && !r.search.includes('with_marks')).length, 0, 'the bare users list is not re-read');
    // A row only the balance rule colours: its own tone, a pill saying why, and only its own clear to offer.
    assert.equal(await lowUser.getAttribute('data-tone'), 'green');
    assert.equal(await lowUser.locator('td').first().evaluate(td => getComputedStyle(td).backgroundColor), 'rgb(240, 253, 244)');
    await lowUser.locator('.user-marks .pill.green').getByText('余额 $1 低于今日总消耗（含订阅） $3', { exact: true }).waitFor();
    assert.equal(await lowUser.getByRole('button', { name: '清除标记', exact: true }).count(), 0, 'nothing mail-related to clear');
    assert.equal(await lowUser.getByRole('button', { name: '清除余额标记', exact: true }).count(), 1, 'a balance-only row still has its own clear action');
    // Both marks on one row: the balance colour wins, and each clear is a separate action.
    assert.equal(await bothUser.getAttribute('data-tone'), 'green', 'a live balance flag outranks the mail colour');
    assert.equal(await bothUser.getByRole('button', { name: '清除标记', exact: true }).count(), 1, 'the mail clear stays when mail is also marked');
    assert.equal(await bothUser.getByRole('button', { name: '清除余额标记', exact: true }).count(), 1);
    assert.equal(await manualUser.getAttribute('data-tone'), null, 'free-form manual mail leaves the row plain');
    // 清除标记: only rows that carry a mail mark offer it, and it returns that one row's mail state to normal.
    const clearButton = row => row.getByRole('button', { name: '清除标记', exact: true });
    assert.equal(await clearButton(secondUser).count(), 0, 'an unmarked user has nothing to clear');
    assert.equal(await clearButton(firstUser).count(), 1); assert.equal(await clearButton(idleUser).count(), 1);
    const clearWrites = writes.length;
    await clearButton(manualUser).click();
    await manualUser.locator('.user-marks .pill').waitFor({ state: 'detached' });
    assert.deepEqual(writes.slice(clearWrites).map(w => [w.method, w.path]), [['POST', '/_helper/api/admin/users/5/mail-marks/clear']]);
    assert.equal(await clearButton(manualUser).count(), 0, 'a cleared row loses the button');
    await idleUser.locator('.pill.amber').getByText(/已发闲置提醒 · /).waitFor();
    assert.equal(await idleUser.getAttribute('data-tone'), 'yellow', 'other rows keep their marks');
    await page.mouse.move(0, 0);
    assert.equal(await firstUser.getAttribute('data-tone'), 'yellow');
    assert.equal(await firstUser.locator('td').first().evaluate(td => getComputedStyle(td).backgroundColor), 'rgb(255, 251, 235)');
    assert.equal(await idleUser.getAttribute('data-tone'), 'yellow');
    assert.equal(await idleUser.locator('td').first().evaluate(td => getComputedStyle(td).backgroundColor), 'rgb(255, 251, 235)');
    assert.equal(await manualUser.getAttribute('data-tone'), null, 'manual-only user row has no tint');
    assert.equal(await manualUser.locator('td').first().evaluate(td => getComputedStyle(td).backgroundColor), 'rgba(0, 0, 0, 0)', 'a plain row keeps the table background');
    assert.equal(await manualUser.locator('.pill.amber').count(), 0, 'manual-only pill is neutral gray, not amber');
    assert.equal(await secondUser.locator('.pill.amber').count(), 0);
    // 清除余额标记 posts only this episode's id and re-reads the list in place; the row untints
    // without the page being reopened, and nothing but the combined endpoint answers the refresh.
    const balanceClear = row => row.getByRole('button', { name: '清除余额标记', exact: true });
    const dismissWrites = () => writes.filter(w => w.path.includes('balance-flag'));
    let readBack = nextCombinedRead();
    failCombined = true; // POST succeeds, but the listing immediately after it does not.
    await balanceClear(lowUser).click();
    assert.equal((await readBack).status(), 503);
    failCombined = false;
    await page.getByText('余额标记已清除', { exact: true }).waitFor();
    assert.deepEqual(dismissWrites().map(w => [w.method, w.path, w.body]), [['POST', '/_helper/api/admin/users/6/balance-flag/dismiss', { balance_flag_id: 'flag-6-a' }]]);
    await untilDom(async () => (await lowUser.getAttribute('data-tone')) === null
      && await lowUser.locator('.user-marks .pill').count() === 0
      && await balanceClear(lowUser).count() === 0, 'a successful dismiss untints the row, drops its badge and its clear without reopening the page');
    assert.equal(await lowUser.getByRole('button', { name: '测试提醒' }).count(), 1, 'the other row actions stay');
    assert.equal(requests.filter(r => /^\/users\/\d+$/.test(r.path)).length, 0, 'no per-user API read for the refresh either');
    // A new episode on the server returns through a foreground refresh, without reloading anything.
    assert.equal(balanceFlags[6], undefined, 'the first dismiss consumed the episode');
    balanceFlags[6] = { tone: 'green', balance: '1', spent: '3', flag: 'flag-6-b' };
    readBack = nextCombinedRead();
    await page.evaluate(() => { window.__setHidden(true); window.__setHidden(false); });
    await readBack;
    await untilDom(async () => (await lowUser.getAttribute('data-tone')) === 'green', 'the new episode tints the row again');
    assert.deepEqual(balanceFlags[6].flag, 'flag-6-b');
    // The episode moves on behind the row's back: the click quotes the id the list last showed, the
    // server refuses it, the error is stated, the list re-reads itself, and a retry succeeds.
    balanceFlags[6].flag = 'flag-6-c';
    readBack = nextCombinedRead();
    await balanceClear(lowUser).click();
    await page.getByText('余额标记已变化或已解除，请刷新后重试', { exact: true }).waitFor();
    await readBack;
    assert.deepEqual(dismissWrites().map(w => w.body), [{ balance_flag_id: 'flag-6-a' }, { balance_flag_id: 'flag-6-b' }], 'the refused attempt quoted the episode the row was drawn with');
    assert.equal(await lowUser.getAttribute('data-tone'), 'green', 'a refused dismiss keeps the mark');
    assert.equal(await balanceClear(lowUser).count(), 1, 'a failed clear can be retried');
    readBack = nextCombinedRead();
    await balanceClear(lowUser).click();
    await readBack;
    await page.getByText('余额标记已清除', { exact: true }).waitFor();
    assert.deepEqual(dismissWrites().at(-1).body, { balance_flag_id: 'flag-6-c' }, 'the retry quotes the episode the list shows now');
    await untilDom(async () => (await lowUser.getAttribute('data-tone')) === null
      && await lowUser.locator('.user-marks .pill').count() === 0
      && await balanceClear(lowUser).count() === 0, 'the retried clear untints the row, drops its badge and its clear');
    // Clearing the balance half of a row that has both marks restores the mail colour underneath it;
    // clearing the mail half afterwards drops the row to plain.
    readBack = nextCombinedRead();
    await balanceClear(bothUser).click();
    await readBack;
    assert.deepEqual(dismissWrites().at(-1).body, { balance_flag_id: 'flag-7-a' });
    await untilDom(async () => (await bothUser.getAttribute('data-tone')) === 'yellow'
      && await clearButton(bothUser).count() === 1
      && await balanceClear(bothUser).count() === 0, 'with the balance mark gone the independent mail colour returns, keeping only the mail clear');
    await clearButton(bothUser).click();
    await bothUser.locator('.user-marks .pill').waitFor({ state: 'detached' });
    assert.equal(await bothUser.getAttribute('data-tone'), null, 'after both clears the row is plain');
    assert.equal(await clearButton(bothUser).count(), 0);
    assert.equal(await bothUser.locator('.pill.amber').count(), 0, 'mail marks on a cleared row are gone');
    // A foreground refresh repaints only the rows: the search filter, its results and an open dialog survive.
    await page.locator('#main input[name=search]').fill('idle');
    assert.equal(await page.locator('#main tbody tr').count(), 1, 'the filter narrows the list to the idle user');
    await idleUser.getByRole('button', { name: '测试提醒' }).click();
    await dialog.getByText('您好 idle-user', { exact: true }).waitFor();
    readBack = nextCombinedRead();
    await page.evaluate(() => { window.__setHidden(true); window.__setHidden(false); });
    await readBack;
    assert.equal(await dialog.locator('h2').textContent(), '测试提醒', 'a refresh never interrupts an open dialog');
    assert.equal(await dialog.getByText('您好 idle-user', { exact: true }).count(), 1, 'the dialog keeps its preview content');
    assert.equal(await page.locator('#main input[name=search]').inputValue(), 'idle', 'a refresh never resets the search filter');
    assert.equal(await page.locator('#main tbody tr').count(), 1, 'the filtered rows survive a refresh');
    await dialog.getByRole('button', { name: '取消', exact: true }).click();
    await page.locator('#main input[name=search]').fill('');
    assert.equal(await page.locator('#main tbody tr').count(), 7);
    await checkPhoneWidth('用户维护');
    // Hold the first preview while a different rule is selected. The late token must never replace the one being confirmed.
    let releaseReminder;
    const reminderGate = new Promise(resolve => { releaseReminder = resolve; });
    const heldPreview = '**/users/2/reminder-preview?rule_id=1';
    await page.route(heldPreview, async route => { await reminderGate; await route.continue(); }, { times: 1 });
    await secondUser.getByRole('button', { name: '测试提醒' }).click(); await reminderTitle.waitFor();
    assert.equal(await reminderUser.count(), 0); assert.equal(await reminderSend.isDisabled(), true);
    await reminderRule.selectOption('2'); await dialog.getByText('提醒 · second', { exact: true }).waitFor();
    const latePreview = page.waitForResponse(heldPreview); releaseReminder(); await latePreview; await page.waitForLoadState('networkidle');
    await dialog.getByText('提醒 · second', { exact: true }).waitFor();
    await dialog.getByText('您好 second', { exact: true }).waitFor();
    for (const message of ['这是一封真实邮件，只用于检查模板与送达；不会计入自动提醒的发送记录，也不会触发禁用。', '该用户目前未达到闲置条件。', '该规则启用中，之后仍会按计划自动提醒。']) await dialog.getByText(message, { exact: true }).waitFor();
    const reminderWrites = () => writes.filter(w => w.path.endsWith('/reminder-test'));
    confirmDialogs = false; await reminderSend.click(); assert.equal(reminderWrites().length, 0);
    confirmDialogs = true;
    const confirmReminder = page.waitForEvent('dialog'); await reminderSend.click();
    assert((await confirmReminder).message().includes('second@example.test'));
    await page.getByText('测试提醒已发送给 second@example.test', { exact: true }).waitFor();
    await secondUser.locator('.pill.amber').getByText(/已发测试提醒 · /).waitFor();
    assert.equal(await secondUser.getAttribute('data-tone'), 'yellow');
    assert.equal(reminderWrites().length, 1);
    assert.deepEqual(reminderWrites()[0].body, { rule_id: 2, token: previewToken(2, 2) });
    assert.equal(reminderWrites()[0].path, '/_helper/api/admin/users/2/reminder-test');

    await page.goto(origin + '/_helper/setup#mail-history');
    // The former history hash opens the combined mail tab and targets history.
    await usersSection.waitFor();
    assert.equal(await page.locator('#navigation .active').textContent(), '用户运营');
    const mailHistoryCardEl = page.locator('.card').filter({ has: page.getByRole('heading', { name: '邮件发送记录', exact: true }) });
    await mailHistoryCardEl.locator('tbody tr').first().waitFor();
    assert.equal(await mailHistoryCardEl.locator('tbody tr').count(), 20, 'mail history page 1 shows 20 rows');
    await mailHistoryCardEl.getByText('显示第 1 到 20 条，共 26 条', { exact: true }).waitFor();
    assert.ok(await mailHistoryCardEl.locator('.pill.amber').filter({ hasText: '闲置提醒' }).count() > 0, 'idle reminder uses amber pill');
    assert.ok(await mailHistoryCardEl.locator('.pill.blue').filter({ hasText: '测试提醒' }).count() > 0, 'test reminder uses blue pill');
    assert.ok(await mailHistoryCardEl.locator('.pill:not(.amber):not(.blue)').filter({ hasText: '手工邮件' }).count() > 0, 'manual mail uses gray pill');
    assert.ok(await mailHistoryCardEl.getByText('原站页内发送', { exact: true }).count() > 0, 'manual_native shows origin caption');
    assert.equal(await mailHistoryCardEl.getByText('未留存正文', { exact: true }).count(), 19);
    assert.equal(requests.filter(r => r.path === '/mail-history/25').length, 0);
    await mailHistoryCardEl.getByRole('button', { name: '查看内容' }).click();
    await dialog.getByText('测试主题 #25', { exact: true }).waitFor();
    assert.match(await dialog.textContent(), /您好 user-1\n<img src=x>内容按纯文本展示/);
    assert.equal(await dialog.locator('img').count(), 0);
    await dialog.getByRole('button', { name: '关闭', exact: true }).click();
    await dialog.getByText(/内容按纯文本展示/).waitFor({ state: 'detached' });
    requests.length = 0;
    await mailHistoryCardEl.getByRole('button', { name: '下一页', exact: true }).click();
    await mailHistoryCardEl.getByText('显示第 21 到 26 条，共 26 条', { exact: true }).waitFor();
    assert.equal(await mailHistoryCardEl.locator('tbody tr').count(), 6);
    assert.deepEqual(requests.map(r => r.method + ' ' + r.path), ['GET /mail-history'], 'mail history pagination never calls render()');
    assert.match(requests[0].search, /page=2&page_size=20&kind=all&max_id=26/);
    const mailKindSelect = mailHistoryCardEl.getByRole('combobox', { name: '邮件类型', exact: true });
    mailHistoryEntries.push({ id: 27, user_id: 99, recipient: 'admin@example.test', kind: 'fingerprint_alert', subject: '指纹告警：账号 #12 触发隔离', at: fpTime });
    await mailKindSelect.selectOption('fingerprint_alert');
    await mailHistoryCardEl.locator('.pill.red', { hasText: '指纹告警' }).waitFor();
    assert.equal(await mailHistoryCardEl.locator('tbody tr').count(), 1);
    mailHistoryEntries.pop();
    requests.length = 0;
    await mailKindSelect.selectOption('idle_reminder');
    await mailHistoryCardEl.getByText('显示第 1 到 7 条，共 7 条', { exact: true }).waitFor();
    assert.equal(await mailHistoryCardEl.locator('.pill.blue').count(), 0, 'idle_reminder filter excludes test reminders');
    assert.equal(requests.at(-1).search, '?page=1&page_size=20&kind=idle_reminder', 'changing kind resets to page 1 without stale max_id');
    await mailKindSelect.selectOption('manual');
    await mailHistoryCardEl.getByText('显示第 1 到 12 条，共 12 条', { exact: true }).waitFor();
    await mailKindSelect.selectOption('all');
    await mailHistoryCardEl.getByText('显示第 1 到 20 条，共 26 条', { exact: true }).waitFor();
    // Failed mail-history load shows in-place retry without re-rendering the page.
    failMailHistory = true;
    await mailHistoryCardEl.getByRole('button', { name: '下一页', exact: true }).click();
    await mailHistoryCardEl.getByText('邮件发送记录读取失败：邮件发送记录暂不可用', { exact: true }).waitFor();
    failMailHistory = false;
    await mailHistoryCardEl.getByRole('button', { name: '重试', exact: true }).click();
    await mailHistoryCardEl.getByText('显示第 21 到 26 条，共 26 条', { exact: true }).waitFor();
    await mailHistoryCardEl.locator('.table-page-nav button[data-page="1"]').click();
    await mailHistoryCardEl.getByText('显示第 1 到 20 条，共 26 条', { exact: true }).waitFor();
    await gotoPage('automations');
    await reminderRulesCard.getByRole('row').filter({ hasText: rules[0].name }).getByRole('button', { name: '测试邮件' }).click();
    await reminderTitle.waitFor(); assert.equal(await reminderRule.inputValue(), '1');
    assert.match(await reminderRule.locator('option:checked').textContent(), /已暂停/);
    assert.equal(await reminderUser.getByRole('option', { name: '无邮箱 · #3' }).evaluate(option => option.matches(':disabled')), true);
    await reminderUser.selectOption({ label: 'first@example.test · #1' }); await dialog.getByText('您好 first', { exact: true }).waitFor();
    await reminderUser.selectOption('2'); await dialog.getByText('您好 second', { exact: true }).waitFor();
    await checkPhoneWidth('闲置规则测试邮件');
    rejectReminder = true; await reminderSend.click();
    await dialog.getByRole('alert').getByText('规则或用户资料在预览后发生了变化，请重新预览后再发送').waitFor();
    assert.deepEqual(reminderWrites().at(-1).body, { rule_id: 1, token: previewToken(2, 1) });
    assert.equal(reminderMarks[2].rule_id, 2, 'a refused test does not overwrite the previous mark');
    rejectReminder = false; await dialog.getByRole('button', { name: '重新预览', exact: true }).click();
    await dialog.getByText('您好 second', { exact: true }).waitFor();
    assert.equal(await reminderSend.isEnabled(), true); assert.equal(reminderWrites().length, 2, 'refreshing the preview never resends mail');
    await dialog.getByRole('button', { name: '取消', exact: true }).click();

    // A send is not cancelled by closing its dialog. A late success must not close the next editor.
    let finishSend, sendStarted;
    const delayedSend = new Promise(resolve => { finishSend = resolve; });
    const inFlight = new Promise(resolve => { sendStarted = resolve; });
    await page.route('**/users/1/reminder-test', async route => { sendStarted(); await delayedSend; await route.continue(); }, { times: 1 });
    await reminderRulesCard.getByRole('row').filter({ hasText: rules[0].name }).getByRole('button', { name: '测试邮件' }).click();
    await reminderUser.selectOption('1'); await dialog.getByText('您好 first', { exact: true }).waitFor();
    await reminderSend.click(); await inFlight;
    await dialog.getByRole('button', { name: '取消', exact: true }).click();
    await gotoPage('rules');
    await usersSection.getByRole('button', { name: '新建邮件模板', exact: true }).click();
    const draftName = dialog.locator('input[name="name"]'); await draftName.fill('保留未保存的草稿');
    finishSend(); await page.getByText('测试提醒已发送给 first@example.test', { exact: true }).waitFor();
    await page.waitForLoadState('networkidle');
    assert(await dialog.isVisible(), 'late send completion preserves the new editor');
    assert.equal(await draftName.inputValue(), '保留未保存的草稿');
    await dialog.getByRole('button', { name: '取消', exact: true }).click();
    await gotoPage('mail-history'); // read the new message, not a stale cached list
    await mailHistoryCardEl.getByText('显示第 1 到 20 条，共 27 条', { exact: true }).waitFor();

    // Repeated clicks in one task cannot get ahead of the in-flight guard, even on localhost.
    const clickTwice = async control => assert.equal(await control.evaluate(button => {
      button.click(); button.click(); return button.disabled;
    }), true);
    const deleteMail = id => mailHistoryCardEl.getByRole('row').filter({ has: page.getByText(`测试主题 #${id}`, { exact: true }) })
      .getByRole('button', { name: '删除', exact: true });
    const mailSize = mailHistoryCardEl.getByRole('combobox', { name: '每页条数', exact: true });
    await smtpDraft.fill('保留相邻邮件服务草稿');
    requests.length = 0;
    confirmDialogs = false;
    const deletePrompt = page.waitForEvent('dialog');
    await deleteMail(25).click();
    assert.match((await deletePrompt).message(), /记录 #25.*\n.*加密正文.*不会撤回或重发.*用户标记.*提醒台账.*审计/);
    assert.equal(requests.length, 0, 'cancelling deletion never reads or deletes the body');
    confirmDialogs = true;
    await clickTwice(deleteMail(25));
    await mailHistoryCardEl.getByText('显示第 1 到 20 条，共 26 条', { exact: true }).waitFor();
    assert.equal(await mailHistoryCardEl.getByRole('button', { name: '查看内容' }).count(), 0);
    await mailKindSelect.selectOption('manual');
    await mailHistoryCardEl.getByText('显示第 1 到 12 条，共 12 条', { exact: true }).waitFor();
    await mailSize.selectOption('10');
    await mailHistoryCardEl.getByText('显示第 1 到 10 条，共 12 条', { exact: true }).waitFor();
    await mailHistoryCardEl.getByRole('button', { name: '下一页' }).click();
    await mailHistoryCardEl.getByText('显示第 11 到 12 条，共 12 条', { exact: true }).waitFor();
    await deleteMail(3).click();
    await mailHistoryCardEl.getByText('显示第 11 到 11 条，共 11 条', { exact: true }).waitFor();
    await deleteMail(2).click();
    await mailHistoryCardEl.getByText('显示第 1 到 10 条，共 10 条', { exact: true }).waitFor();
    assert.equal(await mailKindSelect.inputValue(), 'manual');
    assert.equal(await mailSize.inputValue(), '10');
    assert.deepEqual(requests.filter(r => r.method !== 'GET').map(r => [r.method, r.path]),
      [['DELETE', '/mail-history/25'], ['DELETE', '/mail-history/3'], ['DELETE', '/mail-history/2']]);
    assert(requests.every(r => r.method === 'DELETE' || r.path === '/mail-history'), 'only mail history is reloaded');
    assert.equal(await smtpDraft.inputValue(), '保留相邻邮件服务草稿');

    await page.goto(origin + '/_helper/setup#automations'); await automationsSection.getByText('旧月度奖励规则', { exact: true }).waitFor();
    assert.equal(await automationsSection.getByText('旧订阅倍率规则', { exact: true }).count(), 0, 'retired multiplier rows are hidden from the console list');
    assert.equal(await automationsSection.getByRole('button', { name: '编辑', exact: true }).count(), 1, 'only the monthly rule offers an editor');
    assert.equal(automations.filter(item => item.type === 'subscription_multiplier').length, 1, 'the legacy fixture row stays in the backing store');
    const previewCount = () => writes.filter(w => w.path.endsWith('/preview')).length;
    const previewCallsBefore = previewCount();
    const monthlyPreview = automationsSection.getByRole('button', { name: '预览 / 执行', exact: true }).first();
    const inlinePreview = dialog.getByRole('button', { name: '加载预览', exact: true });
    const cooldownMessage = 'sub2api 请求过于频繁（42 秒后可重试）';
    limitAutomation = true;
    await clickTwice(monthlyPreview);
    await page.locator('#toast').getByText(cooldownMessage, { exact: true }).waitFor();
    assert.equal(previewCount(), previewCallsBefore + 1);
    assert.equal(await monthlyPreview.isEnabled(), true);
    await automationsSection.getByRole('button', { name: '编辑', exact: true }).first().click();
    assert.equal(await dialog.locator('details.more-settings').evaluate(node => node.open), false);
    const economical = dialog.locator('input[name=economical_enabled]');
    assert.equal(await economical.isChecked(), false, 'legacy rules without the field must stay opted out');
    assert.equal(await dialog.locator('select[name="group_id"]').count(), 0, 'monthly editor has no subscription-group selector');
    assert.equal(await dialog.locator('input[name="multiplier"]').count(), 0, 'monthly editor has no multiplier input');
    assert.equal(previewCount(), previewCallsBefore + 1, 'opening monthly rewards editor does not auto-request preview');
    await clickTwice(inlinePreview);
    await dialog.getByText(cooldownMessage, { exact: true }).waitFor();
    assert.equal(previewCount(), previewCallsBefore + 2);
    limitAutomation = false;
    await inlinePreview.click();
    await dialog.locator('[data-automation-inline-preview] table').waitFor();
    assert.equal(await dialog.locator('[data-automation-inline-preview] table').textContent(), '操作名次用户 ID奖励（USD）状态结算余额奖励110150待执行');
    await dialog.locator('input[name="reward_amount"]').first().fill('80');
    assert.equal(await dialog.locator('[data-automation-inline-preview] table').count(), 0, 'changing reward amount immediately clears stale preview table');
    await dialog.locator('[data-preview-stale]').waitFor();
    assert.equal(await dialog.locator('[data-preview-stale]').textContent(), '规则参数已修改，请保存后重新预览。');
    assert.equal(writes.filter(w => w.path.endsWith('/run')).length, 0, 'preview and edit never call execute endpoint');
    await dialog.getByRole('button', { name: '保存', exact: true }).click();
    await automationsSection.getByText(/第 1 名 \$80/).waitFor();
    assert.equal(automations[1].name, '旧月度奖励规则');
    assert.equal(automations[1].timezone, 'Europe/London', 'editing preserves the rule timezone');
    assert.equal(automations[1].rewards[0].amount, 80);
    assert.equal(automations[1].economical_enabled, false);
    // Verify in-flight preview response is ignored if parameters are edited before it returns
    await automationsSection.getByRole('button', { name: '编辑', exact: true }).first().click();
    delayPreviewMs = 200;
    await dialog.getByRole('button', { name: '加载预览', exact: true }).click();
    await dialog.getByText('正在加载已保存规则的执行预览…', { exact: true }).waitFor();
    assert.equal(await economical.isChecked(), false);
    await economical.check();
    await dialog.locator('[data-preview-stale]').waitFor();
    await page.waitForTimeout(260);
    delayPreviewMs = 0;
    assert.equal(await inlinePreview.isDisabled(), true, 'late preview cannot re-enable a dirty form');
    assert.equal(await dialog.locator('[data-automation-inline-preview] table').count(), 0, 'late in-flight preview response is ignored after parameter edit');
    assert.equal(writes.filter(w => w.path.endsWith('/run')).length, 0, 'no execute endpoint called during in-flight preview cancellation');
    await dialog.getByRole('button', { name: '取消', exact: true }).click();
    await automationsSection.getByRole('button', { name: /新建自动化/ }).click();
    assert.deepEqual(await dialog.locator('select[name="type"] option').allTextContents(), ['月度用量排名奖励', '余额低于今日消耗标色'], 'the multiplier type is no longer offered');
    assert.equal(await economical.isChecked(), true, 'a new rule opts in to the economical award');
    await dialog.getByText('启用「\u{1f48e} 最省用户」月度特别奖', { exact: true }).waitFor();
    await dialog.getByText(/月用量 ≥ 1B Token.*结算后 7 天内点击领取/).waitFor();
    await dialog.locator('input[name="reward_amount"]').first().fill('75');
    await dialog.getByRole('button', { name: '保存', exact: true }).click();
    await page.getByText('自动化规则已保存', { exact: true }).waitFor();
    assert.equal(automations[2].type, 'monthly_rewards');
    assert.equal(automations[2].timezone, 'America/New_York', 'new automation uses configured default timezone');
    assert.equal(automations[2].name, '月度用量排名奖励', 'new automation uses the default name');
    assert.equal(automations[2].rewards[0].amount, 75);
    assert.equal(automations[2].economical_enabled, true);
    await automationsSection.getByText('7天点击领取 · 含最省用户奖', { exact: true }).waitFor();
    await automationsSection.getByRole('button', { name: '预览 / 执行', exact: true }).nth(1).click();
    await dialog.getByText('规则预览 · 月度用量排名奖励', { exact: true }).waitFor();
    await dialog.getByRole('button', { name: '关闭', exact: true }).first().click();
    // The balance rule only picks a colour: no reward inputs, green unless changed, and nothing else in its payload.
    await automationsSection.getByRole('button', { name: /新建自动化/ }).click();
    await dialog.locator('select[name="type"]').selectOption('balance_below_usage');
    assert.equal(await dialog.locator('input[name="reward_amount"]').count(), 0, 'no reward inputs on the balance rule');
    assert.equal(await dialog.locator('select[name="color"]').inputValue(), 'green', 'the balance rule defaults to green');
    assert.deepEqual(await dialog.locator('select[name="color"] option').allTextContents(), ['灰色', '黄色', '绿色', '红色', '蓝色']);
    await dialog.getByText('不发邮件、不改余额、不改用户状态', { exact: false }).waitFor();
    await dialog.getByText(/今日总消耗（含订阅）.*时区跟随原站.*通常一分钟内恢复/).waitFor();
    assert.equal(await dialog.locator('input[name="timezone"]').count(), 0, 'the native usage day cannot be overridden');
    await dialog.locator('select[name="color"]').selectOption('red');
    await dialog.getByRole('button', { name: '保存', exact: true }).click();
    await page.getByText('自动化规则已保存', { exact: true }).waitFor();
    const balanceSaved = writes.filter(w => w.method === 'POST' && w.path === '/_helper/api/admin/automations').at(-1).body;
    assert.deepEqual(balanceSaved, { name: '余额低于今日消耗标色', type: 'balance_below_usage', timezone: 'America/New_York', enabled: false, color: 'red' });
    await automationsSection.getByText('余额 < 今日总消耗（含订阅） →', { exact: false }).waitFor();
    assert.equal(await automationsSection.locator('.tone-swatch[data-tone="red"]').count(), 1);
    // Switching it on sends the whole rule back with its colour (the list switch round-trips through PUT).
    await automationsSection.getByRole('row').filter({ hasText: '余额低于今日消耗标色' }).getByRole('checkbox', { name: '已暂停' }).check({ force: true });
    await page.getByText('规则已启用', { exact: true }).waitFor();
    assert.deepEqual(writes.filter(w => w.method === 'PUT' && w.path.startsWith('/_helper/api/admin/automations/')).at(-1).body,
      { name: '余额低于今日消耗标色', type: 'balance_below_usage', timezone: 'America/New_York', enabled: true, color: 'red' });
    // The toast can still be the previous one: count rows only once this row's own switch settled.
    await automationsSection.getByRole('row').filter({ hasText: '余额低于今日消耗标色' }).getByRole('checkbox', { name: '已启用' }).waitFor();
    // A rule named exactly after its type (both default names here) shows that text once: no
    // secondary line repeating it. A distinct custom name keeps the type as its secondary. The row
    // match anchors on the first cell's own name span, so a repeated type caption never confuses it.
    const automationRow = name => automationsSection.getByRole('row').filter({ has: page.locator('td:first-child .name').filter({ hasText: new RegExp(`^${name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}$`) }) });
    const balanceAutomationRow = automationRow('余额低于今日消耗标色');
    assert.equal(await balanceAutomationRow.count(), 1, 'exactly one row carries the balance rule name');
    await balanceAutomationRow.getByText('跟随原站', { exact: true }).waitFor();
    await balanceAutomationRow.getByRole('button', { name: '预览 / 执行' }).click();
    await dialog.getByText('今日总消耗（含订阅，USD）', { exact: true }).waitFor();
    await dialog.getByText('253.466', { exact: true }).waitFor();
    await dialog.getByRole('button', { name: '关闭', exact: true }).first().click();
    assert.equal(await balanceAutomationRow.locator('td:first-child').textContent(), '余额低于今日消耗标色', 'a rule named after its type reads once');
    assert.equal(await balanceAutomationRow.locator('td:first-child .secondary').count(), 0, 'no repeated type caption underneath');
    const monthlyRows = automationRow('月度用量排名奖励');
    assert.equal(await monthlyRows.count(), 1);
    assert.equal(await monthlyRows.locator('td:first-child').textContent(), '月度用量排名奖励', 'the default monthly name reads once too');
    assert.equal(await monthlyRows.locator('td:first-child .secondary').count(), 0);
    const customAutomationRow = automationRow('旧月度奖励规则');
    assert.equal(await customAutomationRow.count(), 1);
    assert.equal(await customAutomationRow.locator('td:first-child').textContent(), '旧月度奖励规则月度用量排名奖励', 'a custom name keeps the type label underneath it');
    const rankingVisibility = modules.visibility.ranking;
    modules.visibility.ranking = 'admin';
    const claimWarning = automationsSection.locator('.notice.warning').filter({ hasText: '普通用户将无法领奖' });
    await monthlyRows.getByRole('checkbox', { name: '已暂停' }).check();
    await claimWarning.waitFor();
    assert.equal(automations[2].economical_enabled, true, 'enabling from the list preserves the award');
    await monthlyRows.getByRole('button', { name: '预览 / 执行' }).click();
    const executeRewards = dialog.getByRole('button', { name: '确认执行', exact: true });
    await executeRewards.waitFor();
    limitAutomation = true;
    await clickTwice(executeRewards);
    await dialog.getByRole('alert').getByText('请在 42 秒后重试', { exact: true }).waitFor();
    assert.equal(writes.filter(w => w.path.endsWith('/run')).length, 1, 'execution is never automatically retried');
    limitAutomation = false;
    await dialog.getByRole('button', { name: '关闭', exact: true }).first().click();
    assert.equal(await smtpDraft.inputValue(), '保留相邻邮件服务草稿');
    await smtpDraft.fill('');
    await monthlyRows.getByRole('checkbox', { name: '已启用' }).uncheck();
    await claimWarning.waitFor({ state: 'hidden' });
    modules.visibility.ranking = rankingVisibility;
    // Rules keep rule configuration only: no settlement history request or card.
    const statisticsRequests = () => requests.map(r => r.path).filter(path => /^\/(analytics|settlements|benchmark)/.test(path));
    requests.length = 0; await gotoPage('rules'); await usersSection.waitFor(); await mailHistoryCardEl.waitFor(); await page.waitForLoadState('networkidle');
    assert.equal(await page.locator('#main').getByText('月度结算记录', { exact: true }).count(), 0, 'monthly settlement history no longer renders in rules');
    assert.deepEqual(statisticsRequests(), [], 'rules requests no settlement history or metrics');
    assert(!requests.some(r => r.path === '/rules' || r.path === '/automations'));
    assert.equal(await automationsSection.count(), 1); await gotoPage('automations');
    assert.equal(await automationsSection.getByRole('link', { name: '结算记录', exact: true }).getAttribute('href'), '#settlements', 'rules link to the relocated settlement history');

    // Gallery and fingerprints share the tab, without reintroducing fixed-question tests or usage scans.
    requests.length = 0; await page.goto(origin + '/_helper/setup#analytics'); await page.locator('.helper-gallery-admin-catalog').waitFor(); await page.waitForLoadState('networkidle');
    assert.equal(await page.locator('#main .benchmark-form, #main .secondary-analytics').count(), 0, 'fixed-question self-test and statistics sections removed from 智商检测');
    assert.equal(await page.locator('#main').getByText('固定题', { exact: false }).count(), 0, 'no self-test wording remains');
    assert.deepEqual(statisticsRequests(), [], '智商检测 requests no statistics or self-test endpoints');
    // Rows render after the catalog requests settle; a same-document navigation may leave networkidle already fired.
    const galleryConfigs = page.locator('[data-gallery-group-id="1"] [data-gallery-config-id]');
    await galleryConfigs.nth(1).waitFor();
    assert.equal(await galleryConfigs.count(), 2, 'both model configs appear in the same upstream group');
    const fp = page.locator('#fingerprint-admin');
    const fpRow = id => fp.locator(`[data-fp-account="${id}"]`);
    const fpFilter = fp.getByLabel('指纹验证状态'), fpSearch = fp.getByLabel('搜索账号、模型、策略或阈值');
    const fpIds = () => fp.locator('tbody tr').evaluateAll(rows => rows.map(row => Number(row.dataset.fpAccount)));
    await fpRow(12).waitFor();
    const gallerySearch = page.locator('[name=gallery_search]');
    await gallerySearch.fill('model-71');
    await page.locator('#gallery-configs a[href="#fingerprints"]').click();
    await page.waitForFunction(() => location.hash === '#fingerprints');
    assert.equal(await fp.locator('tbody tr').first().getAttribute('data-fp-account'), '12');
    assert.equal(await fpRow(12).getByRole('link').getAttribute('href'), '/admin/accounts#helper-fingerprint-12');
    assert.equal(await fpRow(12).getByRole('link').getAttribute('rel'), 'noopener noreferrer');
    assert.match(await fp.locator('.card-header').innerText(), /待复测 2.*已隔离 1.*待核对 1.*最近跳过 1.*无有效结果 1/);
    assert.match(await fpRow(12).innerText(), /连续异常 3\/3/);
    assert.doesNotMatch(await fpRow(12).innerText(), /待复测|下次复测/);
    assert.doesNotMatch(await fpRow(1).innerText(), /悲观|乐观/);
    assert.match(await fpRow(3).innerText(), /账号未开启调度[\s\S]*本轮已跳过/);
    assert.equal(await fpRow(1).getByRole('link').innerText(), '新建与试测');
    assert.equal(await fpRow(4).getByRole('link').innerText(), '检查资源与试测');
    assert.equal(await fpRow(4).getByRole('link').getAttribute('href'), '/admin/accounts#helper-fingerprint-4');
    assert.match(await fpRow(4).innerText(), /未启用[\s\S]*原站 95% 自动停调阈值/);
    assert.doesNotMatch(await fpRow(4).innerText(), /调度开启/);
    await fpRow(4).getByRole('button', { name: '详情' }).click();
    const blockUntil = await page.evaluate(at => new Date(at).toLocaleString('zh-CN', { hour12: false }), fpBlock.until);
    assert.ok((await dialog.innerText()).includes(`${fpBlock.reason}，本次限制截至 ${blockUntil}`));
    assert.equal(await dialog.getByRole('link').innerText(), '检查资源与试测');
    await dialog.getByRole('button', { name: '完成' }).click();
    assert.equal(requests.filter(r => r.path === '/fingerprints').length, 1);
    const fpViewport = page.viewportSize();
    await page.setViewportSize({ width: 1360, height: 1050 });
    await fp.screenshot({ path: path.join(directory, 'fingerprints.png') });
    await page.setViewportSize(fpViewport);
    await fpRow(12).getByRole('button', { name: '详情' }).click();
    await dialog.getByText(/已发送 1\/2/).waitFor();
    assert.match(await dialog.innerText(), /99\.974487%/);
    await dialog.getByRole('button', { name: '完成' }).click();
    await fpFilter.selectOption('recheck');
    assert.deepEqual(await fpIds(), [6, 7], 'only scheduled streaks 1 and 2 are pending, even after a manual pass');
    assert.equal(await fpRow(6).locator('.fp-result .pill.amber').innerText(), '定时异常');
    assert.match(await fpRow(6).innerText(), /乐观 · 阈值 90%[\s\S]*置信度低于 90%/);
    assert.equal(await fpRow(7).locator('.fp-result .pill.green').innerText(), '试测通过');
    for (const id of [6, 7]) {
      const due = await page.evaluate(at => new Date(at).toLocaleString('zh-CN', { hour12: false }), fpAccounts[id - 1].next_at);
      assert.equal(await fpRow(id).locator('.pill.amber').first().innerText(), `待复测 · ${id - 5}/3`);
      assert.ok((await fpRow(id).innerText()).includes(`下次复测：${due}`));
      assert.doesNotMatch(await fpRow(id).innerText(), /已隔离|无有效结果|未通过/);
      await fpRow(id).getByRole('button', { name: '详情' }).click();
      const fpFact = name => dialog.locator('.detail-item').filter({ has: page.getByText(name, { exact: true }) }).locator('dd').innerText();
      assert.equal(await fpFact('当前策略'), id === 6 ? '乐观 · 阈值 90%' : '乐观 · 阈值 88%');
      assert.equal(await fpFact('当前连续异常'), `${id - 5}/3`);
      assert.equal(await fpFact('下次复测时间'), due);
      assert.equal(await fpFact('当次策略'), id === 6 ? '乐观 · 阈值 90%' : '悲观 · 阈值 80%');
      assert.equal(await dialog.locator('.notice.warning').filter({ hasText: /10 分钟复测.*连续 3 次异常/ }).count(), 1);
      assert.equal(await dialog.locator('input, select').count(), 0, 'policy edits stay in the original account dialog');
      if (id === 7) {
        assert.match(await dialog.innerText(), /试测不影响调度或连续异常次数/);
        assert.equal(await dialog.getByText('当次连续异常').count(), 0);
        await checkPhoneWidth('指纹待复测');
      }
      await dialog.getByRole('button', { name: '完成' }).click();
    }
    await fpFilter.selectOption('optimistic');
    assert.deepEqual((await fpIds()).sort((a, b) => a - b), [6, 7, 8, 12]);
    assert.match(await fpRow(8).innerText(), /已停用[\s\S]*定时异常/);
    assert.doesNotMatch(await fpRow(8).innerText(), /待复测|下次复测/);
    await fpSearch.fill('88%'); assert.deepEqual(await fpIds(), [7]);
    await fpSearch.fill(''); await fpFilter.selectOption('pessimistic');
    assert.deepEqual((await fpIds()).sort((a, b) => a - b), [2, 3, 5], 'legacy plans default to pessimistic; no plan is not a default plan');
    assert.match(await fpRow(2).innerText(), /悲观 · 阈值 95%/);
    await fpFilter.selectOption('error');
    assert.equal(await fp.locator('tbody tr').count(), 1);
    await fpRow(5).getByRole('button', { name: '详情' }).click();
    assert.match(await dialog.innerText(), /有效样本 2\/3 · 第 3 条响应未完整结束/);
    assert.match(await dialog.innerText(), /第 2 轮 · 18 秒/);
    assert.match(await dialog.innerText(), /悲观 · 阈值 95%/);
    assert.doesNotMatch(await dialog.innerText(), /当次策略|当次连续异常/, 'never backfill a legacy result from current policy');
    await checkPhoneWidth('指纹检测详情');
    await dialog.getByRole('button', { name: '完成' }).click();
    await fpFilter.selectOption('all');
    await fp.getByRole('button', { name: '下一页' }).click();
    assert.equal(await fp.locator('tbody tr').count(), 3);
    await fpSearch.fill('测试账号 2');
    assert.equal(await fp.locator('tbody tr').count(), 1);
    const fpCommand = async (label, accept) => {
      confirmDialogs = accept;
      const confirmed = page.waitForEvent('dialog');
      await fpRow(2).getByRole('button', { name: label }).click();
      assert.match((await confirmed).message(), /测试账号 2 #2/);
      await page.waitForFunction(() => !document.querySelector('#fingerprint-admin [inert]'));
    };
    await fpCommand('停用验证', false);
    assert.equal(requests.filter(r => r.path.endsWith('/2/confirm')).length, 0);
    await fpCommand('停用验证', true);
    await fpRow(2).getByText('已停用', { exact: true }).waitFor();
    fpFailure = true;
    await fpCommand('恢复原计划', true);
    await fp.getByText('账号目录不可用').waitFor();
    assert.equal(await fp.locator('tbody tr').count(), 0);
    fpFailure = false;
    await fp.getByRole('button', { name: '重试' }).click();
    await fpRow(2).getByText('已启用', { exact: true }).waitFor();
    assert.equal(await gallerySearch.inputValue(), 'model-71');
    assert.equal(requests.filter(r => r.path === '/gallery').length, 1);
    assert.equal(requests.filter(r => r.path.startsWith('/fingerprints/') && r.path.endsWith('/confirm')).length, 2);
    await gallerySearch.fill('');
    await fpSearch.fill('');

    // The split views must not request each other's data, even when an endpoint is unavailable.
    const mainRegion = page.locator('#main'), records = page.locator('#rewards-settlements');
    const rowText = async index => (await records.locator('tbody tr').nth(index).textContent()).replace(/\s+/g, ' ');
    requests.length = 0; await gotoPage('settlements');
    await records.locator('table').waitFor();
    await mainRegion.locator('.metric-ranking').waitFor();
    assert.equal(await records.getByText('正在读取结算记录…', { exact: true }).count(), 0, 'settlement records do not wait for metrics');
    assert.equal(await records.locator('tbody tr').count(), 8, 'settlement history moved out of rules');
    assert.deepEqual([...new Set(requests.map(r => r.path))].sort(), ['/analytics/ranking', '/automations', '/settlements', '/status']);
    assert.deepEqual((await records.locator('tbody tr td:nth-child(2)').allTextContents()).slice(0, 4),
      ['第 1 名 · 双冠', '第 2 名', '第 3 名', '\u{1f48e} 最省用户（单价 $0.25/1M） · 双冠'], 'latest month ranks first, followed by the economical award');
    assert.deepEqual((await records.locator('tbody .pill').allTextContents()).slice(0, 4), ['已领取', '待领取', '已过期', '已放弃（二选一）']);
    const claimDeadline = await page.evaluate(at => new Date(at).toLocaleString('zh-CN', { hour12: false }), settlements[2].claim_expires_at);
    assert.equal(await records.locator('tbody tr').nth(1).locator('td').nth(7).textContent(), `领取截止 ${claimDeadline}`);
    assert((await rowText(4)).startsWith('2026-102026-10-01 — 2026-10-31第 1 名#101$80$245.80已发放旧月度奖励规则'), 'legacy snapshots keep the paid status and originating rule');
    assert.equal(await records.locator('tbody tr').nth(4).locator('td').last().textContent(), '已核对余额记录');
    const uncertainRow = records.locator('tbody tr').filter({ hasText: '#103' });
    assert.deepEqual((await uncertainRow.locator('td').allTextContents()).slice(1, 6), ['第 3 名', '#103', '$10', '$128.60', '待人工核对']);
    assert.match(await uncertainRow.textContent(), /旧月度奖励规则.*fixture：发放结果未知，等待人工核对/, 'uncertain payout keeps its rule and reason');
    assert((await rowText(7)).includes('已跳过') && (await rowText(7)).includes('规则 #removed-rule'), 'records of deleted rules keep the rule ID fallback');
    await records.getByText('存在待核对的发放记录，这些记录不会自动重试。请先在 sub2api 核查余额变更记录，确认结果后再处理，避免重复奖励。', { exact: true }).waitFor();
    const pricing = page.locator('#business-costs');
    requests.length = 0; await gotoPage('costs');
    await pricing.getByRole('heading', { name: '分组月费' }).waitFor();
    await pricing.getByLabel('选择分组', { exact: true }).waitFor();
    await pricing.getByRole('button', { name: '编辑折算基准' }).waitFor();
    assert.equal(await pricing.getByRole('button', { name: '新增成本项' }).count(), 0, 'costs are managed only in operations');
    await pricing.locator('.empty').getByText('暂无补录模型信息').waitFor();
    await page.waitForLoadState('networkidle');
    assert.deepEqual([...new Set(requests.map(r => r.path))].sort(), ['/analytics/models', '/group-costs', '/operations', '/operations/cost-items', '/price-comparison', '/pricing-settings', '/status']);
    assert.equal(requests.filter(r => r.path === '/analytics/models').length, 1, 'summary and pricing share one group report');
    assert.equal(requests.filter(r => r.path === '/operations').length, 1, 'month summary uses the ledger response');
    const modelsCard = mainRegion.locator('.card').filter({ has: page.getByRole('heading', { name: '模型维度价格统计' }) });
    const rankingCard = mainRegion.locator('.card').filter({ has: page.getByRole('heading', { name: '用户用量排名' }) });
    const openMetric = async card => {
      await gotoPage(card === modelsCard ? 'pricing' : 'rewards');
      await card.locator('tbody tr').first().waitFor();
    };
    metricFailure['/analytics/models'] = 403;
    await gotoPage('pricing'); await page.reload(); await mainRegion.getByText('此统计暂不可用', { exact: true }).waitFor();
    assert.equal(await mainRegion.getByText('此统计暂不可用', { exact: true }).count(), 1);
    assert.equal(await mainRegion.getByText('正在读取统计数据…', { exact: true }).count(), 0);
    await page.screenshot({ path: path.join(directory, 'pricing-metric-denied.png'), fullPage: true });
    delete metricFailure['/analytics/models'];
    failSettlements = true; metricCoverage = 'unavailable';
    await gotoPage('settlements'); await records.getByText('结算记录读取失败：结算记录暂不可用', { exact: true }).waitFor();
    assert.equal(await records.locator('table').count(), 0, 'failed records show an error instead of an empty history');
    await openMetric(rankingCard); await openMetric(modelsCard);
    await mainRegion.getByText('公开价格库暂不可用。', { exact: true }).waitFor();
    const uncoveredModels = mainRegion.locator('.card').filter({ has: page.getByRole('heading', { name: '模型维度价格统计' }) });
    for (const name of ['参考用量价', '价格对比']) assert.equal(await uncoveredModels.getByRole('columnheader', { name, exact: true }).count(), 1, 'all-null prices keep their header');
    assert.equal(await uncoveredModels.getByRole('columnheader', { name: '上游账号记账成本', exact: true }).count(), 0, 'account cost is present only when supplied');
    failSettlements = false; metricCoverage = 'ok';
    await gotoPage('settlements'); await records.locator('table').waitFor(); await openMetric(rankingCard);
    assert.equal(await mainRegion.locator('table').count(), 2); assert.equal(await mainRegion.locator('.notice.error').count(), 0);
    assert.equal(await page.getByRole('link', { name: '排名与奖励', exact: true }).getAttribute('aria-current'), 'page');
    // Metric tables: column 0 is pinned, the column order never follows the server's JSON field order, and rows page client-side.
    assert.equal(await rankingCard.locator('.card-header p').textContent(), '近 30 天：2026 年 11 月 11 日至 12 月 10 日', 'ranking card header subtitle displays exact date range');
    assert.deepEqual(await rankingCard.locator('thead th').allTextContents(), ['邮箱', '排名', '用户', '请求数', '输入 Token', '输出 Token', 'Token', '用量扣费（额度）', '用户 ID'], 'ranking leads with the email and closes with the numeric user ID although the server listed user_id first');
    for (const [card, first] of [[modelsCard, 'fixture-model'], [rankingCard, 'fixture-user@example.test']]) {
      await openMetric(card);
      assert.equal(await card.locator('thead th.sticky-col').count(), 1, 'exactly the first header is pinned');
      assert.equal(await card.locator('thead th').first().evaluate(node => node.classList.contains('sticky-col')), true, 'the first header is the pinned one');
      const pinned = card.locator('tbody td.sticky-col').first();
      assert.equal(await pinned.textContent(), first); assert.equal(await pinned.getAttribute('title'), first, 'pinned cells keep their full text for hover');
      assert.equal(await card.locator('tbody tr').count(), 10, 'the first page shows ten rows');
      await card.getByText('显示第 1 到 10 条，共 12 条', { exact: true }).waitFor();
      assert.equal(await card.getByRole('button', { name: '上一页', exact: true }).isDisabled(), true, 'the first page has nothing before it');
      assert.deepEqual(await card.locator('.table-page-nav button').evaluateAll(nodes => nodes.map(node => node.getAttribute('aria-label') || node.textContent)), ['上一页', '1', '2', '下一页']);
      assert.equal(await card.locator('.table-page-nav [aria-current="page"]').textContent(), '1');
    }
    await openMetric(modelsCard);
    assert.deepEqual(await modelsCard.locator('thead th').allTextContents(), ['模型', '请求数', '输入 Token', '输出 Token', '缓存读取 Token', '缓存写入 Token', '总 Token', '用量扣费（额度）', '本站折算价', '参考用量价', '价格对比', '站内标准计费', '上游账号记账成本'], 'models lead with the model name, then usage and cost; a field only the last row carries still gets its column');
    const modelRows = modelsCard.locator('tbody tr');
    const modelGroup = modelsCard.getByRole('combobox', { name: 'API Key 所属分组' });
    const modelHeadline = modelsCard.getByRole('heading', { name: '预计节省 ¥0.80（5.71%）', exact: true });
    await modelHeadline.waitFor();
    await modelsCard.getByText('仅 3 个可比模型：官方参考 ¥14.00 ｜ 本站折算 ¥13.20（扣 132.00 额度）', { exact: true }).waitFor();
    await modelsCard.getByText('9 个模型未计入比价。', { exact: true }).waitFor();
    await modelsCard.getByText('比较范围：按量分组 · 2026-11-01 至 2026-11-30 · 全组用户的余额扣费', { exact: true }).waitFor();
    assert.equal(await modelGroup.inputValue(), '1');
    assert.deepEqual(await modelGroup.locator('option').allTextContents(), ['按量分组', '公开备用']);
    await modelGroup.selectOption('2');
    await modelsCard.getByText('比较范围：公开备用 · 2026-11-01 至 2026-11-30 · 全组用户的余额扣费', { exact: true }).waitFor();
    await modelsCard.getByRole('combobox', { name: 'API Key 所属分组' }).selectOption('1');
    await modelsCard.getByText('比官方参考价便宜 ¥1.80（20%）', { exact: true }).waitFor();
    const siteTrigger = modelRows.first().locator('td').nth(8).getByRole('button');
    await siteTrigger.hover();
    const breakdown = page.locator('[role="tooltip"]:visible');
    await breakdown.filter({ hasText: /72\s*额度.*10\s*额度\/元.*7\.20/ }).waitFor();
    await siteTrigger.focus(); await page.keyboard.press('Escape'); await breakdown.waitFor({ state: 'hidden' });
    assert.equal(await modelRows.first().locator('td').nth(1).getByRole('button').count(), 0, 'no calculation trigger on raw request counts');
    const presented = ['用量扣费（额度）', '本站折算价', '参考用量价', '价格对比', '站内标准计费', '上游账号记账成本'];
    for (const name of presented) assert((await modelsCard.getByRole('columnheader', { name, exact: true }).getAttribute('title')).length > 4);
    const firstCounts = await modelRows.first().locator('td').evaluateAll(cells => cells.slice(1, 7).map(cell => [cell.textContent, cell.title]));
    assert.deepEqual(firstCounts, [['1.3K', '1250'], ['1.2M', '1200000'], ['1.1B', '1100000000'], ['5.0K', '5000'], ['0', '0'], ['1.1B', '1101205000']]);
    assert.deepEqual(await modelRows.evaluateAll(rows => rows.slice(0, 5).map(row => row.cells[10].textContent)), ['比官方参考价便宜 ¥1.80（20%）', '比官方参考价贵 ¥1.00（33.33%）', '与官方参考价持平', '扣费数据无效', '未收录参考价']);
    assert.deepEqual((await modelRows.nth(3).locator('td').allTextContents()).slice(8, 10), ['扣费数据无效', '¥3.00（管理员补录）']);
    assert.deepEqual((await modelRows.nth(4).locator('td').allTextContents()).slice(8, 10), ['¥0.14', '未收录参考价']);
    assert.equal(await modelsCard.locator('.metric-profit,.metric-loss').count(), 0);
    assert.deepEqual(await modelRows.evaluateAll(rows => rows.slice(0, 5).map(r => r.className)), ['price-cheaper','price-dearer','','','']);
    await page.mouse.move(0, 0);
    for (const [index, expected] of ['rgb(236, 253, 245)', 'rgb(254, 242, 242)'].entries()) {
      assert.deepEqual(await modelRows.nth(index).locator('td').evaluateAll(cells => [...new Set(cells.map(c => getComputedStyle(c).backgroundColor))]), [expected]);
    }
    await openMetric(rankingCard);
    const rankingRows = rankingCard.locator('tbody tr');
    assert.deepEqual(await rankingRows.evaluateAll(rows => rows.slice(0, 4).map(row => row.className)), ['metric-top-1', 'metric-top-2', 'metric-top-3', '']);
    // Each entry is [rest, hover, left accent] in rank order.
    const medalColors = {
      light: [['255, 251, 235', '254, 243, 199', '245, 158, 11'], ['243, 244, 246', '229, 231, 235', '107, 114, 128'], ['255, 247, 237', '255, 237, 213', '249, 115, 22']],
      dark: [['43, 39, 38', '64, 59, 51', '251, 191, 36'], ['32, 39, 59', '50, 61, 77', '156, 163, 175'], ['43, 34, 39', '64, 53, 52', '251, 146, 60']]
    };
    for (const dark of [false, true]) {
      await page.evaluate(value => document.documentElement.classList.toggle('dark', value), dark);
      await rankingCard.locator('thead th.sticky-col').hover();
      const scrolled = await rankingCard.locator('.table-wrap').evaluate(wrap => { wrap.scrollLeft = 250; return wrap.scrollLeft; });
      assert(scrolled > 0, 'probe medal rows with usage cells scrolled behind the identity column');
      assert.equal(await rankingRows.nth(3).locator('.sticky-col').evaluate(cell => getComputedStyle(cell).backgroundColor), dark ? 'rgb(30, 41, 59)' : 'rgb(255, 255, 255)', 'rank four keeps its ordinary pinned background');
      for (const [index, [rest, hover, accent]] of medalColors[dark ? 'dark' : 'light'].entries()) {
        const cells = rankingRows.nth(index).locator('td'), pinned = cells.first();
        for (const color of [rest, hover]) {
          if (color === hover) await pinned.hover();
          const covered = await pinned.evaluate(cell => {
            const box = cell.getBoundingClientRect(), y = box.top + box.height / 2;
            return cell.closest('.table-wrap').scrollLeft > 0 && [box.left + 3, box.right - 3].every(x => cell.contains(document.elementFromPoint(x, y)));
          });
          assert(covered, `rank ${index + 1}: the pinned identity is on top after a horizontal scroll`);
          const backgrounds = await cells.evaluateAll(nodes => nodes.map(node => getComputedStyle(node).backgroundColor));
          assert.deepEqual([...new Set(backgrounds)], [`rgb(${color})`], `rank ${index + 1}: every cell has the opaque medal background`);
        }
        assert((await pinned.evaluate(cell => getComputedStyle(cell).boxShadow)).includes(`rgb(${accent}) 3px 0px 0px 0px inset`), `rank ${index + 1}: 3px left accent`);
      }
    }
    await page.evaluate(() => document.documentElement.classList.remove('dark'));
    // A user without an email on file is still named in the pinned column.
    const noEmail = rankingCard.locator('tbody tr').nth(1).locator('td.sticky-col');
    assert.equal(await noEmail.textContent(), 'fixture-user-2'); assert.equal(await noEmail.getAttribute('title'), 'fixture-user-2');
    // Each card pages on its own.
    await openMetric(modelsCard);
    await modelsCard.getByRole('button', { name: '下一页', exact: true }).click();
    await modelsCard.getByText('显示第 11 到 12 条，共 12 条', { exact: true }).waitFor();
    assert.equal(await modelsCard.locator('tbody tr').count(), 2, 'the last page shows the remaining rows');
    assert(await modelHeadline.isVisible(), 'the complete official total remains on page two');
    assert.equal(await modelsCard.getByRole('button', { name: '下一页', exact: true }).isDisabled(), true, 'the last page has nothing after it');
    assert.equal(await modelsCard.locator('tbody td.sticky-col').first().textContent(), 'fixture-model-11');
    await openMetric(rankingCard);
    assert.equal(await rankingCard.locator('tbody tr').count(), 10, 'separate ranking opens on its own first page');
    assert.equal(await rankingCard.locator('.table-pagination-summary').textContent(), '显示第 1 到 10 条，共 12 条');
    await rankingCard.getByRole('button', { name: '下一页', exact: true }).click();
    await rankingCard.getByText('显示第 11 到 12 条，共 12 条', { exact: true }).waitFor();
    assert.equal(await rankingCard.locator('tbody tr').count(), 2);
    assert.deepEqual(await rankingCard.locator('tbody tr td:nth-child(2)').allTextContents(), ['11', '12'], 'an ordered admin list without explicit ranks continues the numbering on page two');
    assert.equal(await modelsCard.count(), 0);
    assert.equal(await rankingCard.locator('tbody td.sticky-col').last().getAttribute('title'), 'fixture-user-12@example.test');
    for (const card of [modelsCard, rankingCard]) {
      await openMetric(card);
      await card.getByRole('combobox', { name: '每页条数' }).selectOption('20');
      await card.getByText('显示第 1 到 12 条，共 12 条', { exact: true }).waitFor();
      assert.equal(await card.locator('tbody tr').count(), 12, 'a larger page shows every row');
      assert.equal(await card.getByRole('button', { name: '上一页', exact: true }).isDisabled(), true, 'changing the page size returns to the first page');
      assert.equal(await card.getByRole('button', { name: '下一页', exact: true }).isDisabled(), true);
      assert.equal(await card.getByRole('combobox', { name: '每页条数' }).inputValue(), '20');
    }
    await page.setViewportSize({ width: 1280, height: 1000 });
    const longEmailCell = rankingCard.locator('td.sticky-col').filter({ hasText: longEmail });
    const isClipped = cell => cell.scrollWidth > cell.clientWidth;
    assert.equal(await longEmailCell.evaluate(isClipped), false, 'the full address fits the desktop ranking column');
    await page.screenshot({ path: path.join(directory, 'rewards-desktop.png'), fullPage: true });
    const reviewAction = settlements[0].actions[2]; reviewAction.status = 'done';
    await gotoPage('settlements'); await page.reload(); await records.locator('table').waitFor();
    assert.equal(await records.locator('.notice.warning').count(), 0, 'completed-only history needs no uncertain-payout warning');
    assert(!(await records.textContent()).includes('null'), 'optional warning never renders a literal null');
    reviewAction.status = 'needs_review';
    await page.reload(); await records.locator('.notice.warning').waitFor();
    for (const width of [390, 320]) { await page.setViewportSize({ width, height: 844 }); assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `rewards has no page-wide overflow at ${width}px`); }
    // Scrolled sideways on a phone, the pinned column stays on the table's left edge, leaves room for the
    // other columns, and the pagination controls wrap inside the card instead of being clipped.
    await page.setViewportSize({ width: 390, height: 844 });
    await openMetric(rankingCard);
    assert.equal(await longEmailCell.evaluate(isClipped), true, 'the same address still truncates on a phone');
    assert.equal(await longEmailCell.getAttribute('title'), longEmail, 'the truncated address keeps its full title');
    for (const [card, name] of [[modelsCard, 'models'], [rankingCard, 'ranking']]) {
      await openMetric(card);
      const pinned = await card.evaluate(async node => {
        const wrap = node.querySelector('.table-wrap');
        wrap.scrollLeft = 120;
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        const wrapBox = wrap.getBoundingClientRect(), cellBox = node.querySelector('tbody td.sticky-col').getBoundingClientRect();
        return { scrolled: wrap.scrollLeft, wrap: wrapBox.left, cell: cellBox.left, width: cellBox.width, half: innerWidth / 2, cardRight: node.getBoundingClientRect().right,
          controlsRight: Math.max(...[...node.querySelectorAll('.table-page-nav button, .table-page-size select')].map(control => control.getBoundingClientRect().right)) };
      });
      assert.equal(pinned.scrolled, 120, `${name}: the table overflows its card and really scrolled`);
      assert(Math.abs(pinned.cell - pinned.wrap) <= 1, `${name}: the pinned column stays on the table's left edge (cell ${pinned.cell}, wrap ${pinned.wrap})`);
      assert(pinned.width <= pinned.half, `${name}: the pinned column leaves room for the other columns (${pinned.width}px)`);
      assert(pinned.controlsRight <= pinned.cardRight, `${name}: the pagination controls wrap inside the card instead of being clipped`);
    }
    await page.setViewportSize({ width: 390, height: 844 }); await page.evaluate(() => document.documentElement.classList.add('dark')); await page.waitForTimeout(350);
    await page.screenshot({ path: path.join(directory, 'rewards-mobile-dark.png'), fullPage: true });
    // A long page window on the narrowest phone: seven page numbers, then the widest window with both
    // ellipses. The joined button row must stay inside the card instead of being clipped by it.
    await page.setViewportSize({ width: 320, height: 844 });
    for (const [count, steps, expected] of [[70, [], ['上一页', '1', '2', '3', '4', '5', '6', '7', '下一页']], [95, ['3', '5'], ['上一页', '1', '…', '3', '4', '5', '6', '7', '…', '10', '下一页']]]) {
      metricRows = count;
      await page.reload(); await mainRegion.locator('.table-pagination').first().waitFor();
      if (count === 70) {
        await rankingRows.first().waitFor();
        assert.equal(await rankingRows.first().getAttribute('class'), '', 'a tentative top-three rank has no tint');
        assert.equal(await rankingRows.nth(1).getAttribute('class'), 'metric-top-1', 'the API rank takes priority over row order');
      }
      for (const card of [modelsCard, rankingCard]) {
        await openMetric(card);
        for (const target of steps) await card.getByRole('button', { name: target, exact: true }).click();
        const bar = await card.locator('.table-page-nav').evaluate(node => ({ names: [...node.querySelectorAll('button, .table-page-ellipsis')].map(item => item.getAttribute('aria-label') || item.textContent), current: node.querySelector('[aria-current="page"]')?.textContent,
          right: node.getBoundingClientRect().right, cardRight: node.closest('.card').getBoundingClientRect().right, rows: node.closest('.card').querySelectorAll('tbody tr').length }));
        assert.deepEqual(bar.names, expected, `${count} rows: the page window follows upstream's first, …, current ± 2, …, last`);
        assert.equal(bar.current, steps.at(-1) || '1'); assert.equal(bar.rows, 10);
        assert(bar.right <= bar.cardRight, `${count} rows: the page buttons stay inside the card at 320px (${bar.right} > ${bar.cardRight})`);
      }
    }
    metricRows = 12;
    // Opening an editor does not freeze the other card's data: simulate another admin saving before submit.
    const costCard = mainRegion.locator('.card').filter({ has: page.getByRole('heading', { name: '成本项', exact: true }) });
    const priceCard = pricing.locator('.card').filter({ has: page.getByRole('heading', { name: '模型官方信息补录', exact: true }) });
    const openCosts = async () => { await page.goto(origin + '/_helper/setup#operations'); await costCard.getByRole('button', { name: '新增成本项' }).waitFor(); };
    const openPrices = async () => { await page.goto(origin + '/_helper/setup#costs'); await priceCard.getByRole('button', { name: '补录模型信息' }).waitFor(); };
    await openCosts();
    const lastPricingPut = () => writes.filter(w => w.path.endsWith('/pricing-settings') && w.method === 'PUT').at(-1).body;
    const submitPricing = () => dialog.getByRole('button', { name: '保存', exact: true }).click();
    await costCard.getByRole('button', { name: '新增成本项' }).click();
    const submittedCost = { name: '机房', category: 'custom_hosting', currency: 'USD', original_amount: '1.25', period: 'day', payment_icon: 'wechat', payment_method: '微信支付', paid_at: '2026-11-01', paid_time: '22:36' };
    const cost = { ...submittedCost, entry_id: 10, entry_state: 'valid', cny_amount: '9.00', amount: '90.00' };
    const method = dialog.getByRole('combobox', { name: '支付方式', exact: true });
    const paymentId = dialog.locator('[name=payment_icon]');
    assert.equal(await method.evaluate(node => node.tagName), 'SELECT');
    assert.equal(await dialog.getByRole('button', { name: '选择支付方式' }).count(), 0);
    const presetIds = await page.evaluate(() => PAYMENT_METHODS.map(m => {
      const icon = paymentIcon(m.id, 'check-icon');
      return icon instanceof SVGSVGElement && icon.classList.contains('check-icon') && icon.childElementCount === m.paths.length + (m.rects || []).length ? m.id : null;
    }));
    assert.deepEqual(presetIds, ['alipay', 'wechat', 'card', 'stripe', 'paypal', 'visa', 'mastercard', 'unionpay', 'usdt', 'bank', 'cash']);
    await checkPhoneWidth('成本项支付方式');
    await method.selectOption('支付宝'); assert.equal(await paymentId.inputValue(), 'alipay');
    await method.selectOption(''); assert.equal(await paymentId.inputValue(), '');
    await method.selectOption(cost.payment_method); assert.equal(await paymentId.inputValue(), cost.payment_icon);
    await dialog.getByLabel('名称', { exact: true }).fill(cost.name);
    assert.equal(await dialog.getByLabel('币种').inputValue(), 'CNY');
    await dialog.getByLabel('币种').selectOption('USD');
    await dialog.getByLabel('原币金额').fill(cost.original_amount);
    const category = dialog.getByRole('combobox', { name: '成本分类' });
    assert.equal(await category.inputValue(), ''); assert.equal(await category.locator('option[value=custom_inactive]').count(), 0);
    await submitPricing(); assert.equal(await category.evaluate(node => node.validity.valueMissing), true);
    await dialog.getByText('新建公开分类').click(); await dialog.getByLabel('公开分类名称', { exact: false }).fill('托管设备');
    await dialog.getByRole('button', { name: '创建并选用' }).click();
    await page.waitForFunction(() => document.querySelector('#editor [name=category]').value === 'custom_hosting');
    assert.equal(await dialog.getByLabel('每月自动记账').isChecked(), false);
    await dialog.getByLabel('周期').selectOption(cost.period);
    await submitPricing(); assert.equal(await dialog.getByLabel('支付日期').evaluate(date => date.validity.valueMissing), true);
    await dialog.getByLabel('周期').selectOption('month'); assert.equal(await dialog.getByLabel('支付日期').evaluate(date => date.required), false);
    await dialog.getByLabel('周期').selectOption(cost.period); await dialog.getByLabel('支付日期').fill(cost.paid_at);
    await dialog.getByText(/首次入账时留空，自动填入保存时的站点时间/).waitFor();
    assert.equal(await dialog.locator('[name=paid_time]').inputValue(), '');
    await dialog.getByLabel(/支付时间/).fill(cost.paid_time);
    await dialog.getByText(/名称会作为备注显示/).waitFor();
    const price = { input: '2.00', output: '4.25', cache_read: null, cache_write: null };
    const otherPrices = { 'fixture-alpha': price, 'fixture-beta': { ...price, input: '1.00' } };
    pricingSettings.model_prices = otherPrices;
    await submitPricing(); await costCard.getByText(cost.name, { exact: true }).waitFor();
    cost.cost_id = lastPricingPut().cost_items[0].cost_id;
    assert.match(cost.cost_id, /^[a-f0-9]{32}$/);
    assert.deepEqual(lastPricingPut(), { cost_items: [{ ...submittedCost, cost_id: cost.cost_id }], model_prices: otherPrices });
    assert.deepEqual((await costCard.locator('tbody td').allTextContents()).slice(0, 8), ['机房已入账', '托管设备', '日', 'USD 1.25', '90.00', '2700.00', cost.payment_method, `${cost.paid_at} ${cost.paid_time}`]);
    assert.equal(await costCard.locator('tbody td').nth(6).locator('svg').evaluate(svg => svg.outerHTML === paymentIcon('wechat', 'h-5 w-5').outerHTML), true);
    // The item's payment date alone can change between opening and saving, before ETag protection begins.
    await costCard.locator('tbody tr').getByRole('button', { name: '编辑' }).click();
    assert.equal(await method.inputValue(), cost.payment_method); assert.equal(await dialog.getByLabel('支付日期').inputValue(), cost.paid_at);
    assert.equal(await dialog.getByLabel('原币金额').inputValue(), '1.25'); assert.equal(await dialog.getByLabel('币种').inputValue(), 'USD');
    pricingSettings.cost_items[0].paid_at = '2026-11-02';
    const writesBeforeStaleCost = writes.length;
    await submitPricing(); await dialog.getByRole('alert').getByText('成本项已变更，请重新打开页面后重试。').waitFor();
    assert.equal(writes.length, writesBeforeStaleCost, 'a payment-only edit is not overwritten');
    await dialog.getByRole('button', { name: '取消', exact: true }).click();
    pricingSettings.cost_items[0].paid_at = cost.paid_at;
    await openPrices();
    const supplementRow = name => priceCard.locator('.supplement-row').filter({ has: page.locator('.supplement-name').filter({ hasText: new RegExp(`^${name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}$`) }) });
    const expandSupplement = async row => {
      if (!await row.locator('details').evaluate(node => node.open)) await row.locator('.supplement-summary').click();
    };
    const alpha = supplementRow('fixture-alpha');
    await alpha.getByRole('button', { name: '编辑' }).click();
    const editedModel = dialog.getByRole('textbox', { name: '模型', exact: true });
    assert.equal(await editedModel.inputValue(), 'fixture-alpha');
    assert.equal(await editedModel.evaluate(input => input.readOnly), true);
    assert.equal(requests.filter(r => r.path === '/pricing-models').length, 0, 'editing needs no model list');
    await dialog.locator('[name=output]').fill('0');
    await dialog.locator('[name=input]').fill('');
    const annual = { name: '域名', period: 'year', amount: '10.00' };
    pricingSettings.cost_items.unshift(annual);
    await submitPricing(); await dialog.waitFor({ state: 'hidden' });
    const nullCaps = { context_tokens: null, max_output_tokens: null, input_modalities: null, output_modalities: null, reasoning_efforts: null, supports_reasoning: null };
    const changedPrices = { ...otherPrices, 'fixture-alpha': { ...price, ...nullCaps, input: null, output: '0' } };
    assert.deepEqual(lastPricingPut(), { cost_items: [annual, cost], model_prices: changedPrices });
    assert.equal(await costCard.count(), 1, 'the budget remains alongside the price editor');
    const addPrice = priceCard.getByRole('button', { name: '补录模型信息' });
    const chooseModel = dialog.getByRole('combobox', { name: '模型', exact: true });
    const savePrice = dialog.getByRole('button', { name: '保存', exact: true });
    let releaseCatalog;
    const catalogGate = new Promise(resolve => { releaseCatalog = resolve; });
    await page.route('**/admin/pricing-models', async route => { await catalogGate; await route.continue(); }, { times: 1 });
    await addPrice.click();
    assert.equal(await savePrice.isDisabled(), true, 'an in-flight catalog does not allow saving');
    releaseCatalog();
    await dialog.getByText('部分分组的模型清单暂不可用', { exact: true }).waitFor();
    await dialog.getByText('测试分组暂不可用', { exact: true }).waitFor();
    assert.equal(await chooseModel.inputValue(), '');
    assert.equal(await chooseModel.evaluate(select => select.required && select.options[0].text === '选择模型'), true);
    assert.deepEqual(await chooseModel.locator('optgroup').evaluateAll(groups => groups.map(g => [g.label, [...g.children].map(o => [o.text, o.disabled])])), [
      ['有用量', [['fixture-empty', false]]], ['其他', [['fixture-other', false]]], ['已补录', [['fixture-beta 已补录', true], ['fixture-alpha 已补录', true]]]
    ]);
    await chooseModel.selectOption('fixture-empty');
    assert.equal(await dialog.getByPlaceholder('未知', { exact: true }).count(), 4);
    const putsBeforeEmptyPrice = writes.filter(w => w.path.endsWith('/pricing-settings') && w.method === 'PUT').length;
    await submitPricing(); await dialog.getByRole('alert').getByText('至少填写一种单价或模型信息').waitFor();
    assert.equal(writes.filter(w => w.path.endsWith('/pricing-settings') && w.method === 'PUT').length, putsBeforeEmptyPrice, 'an empty entry never reaches the server');
    await dialog.locator('[name=input]').fill('1000001');
    await submitPricing(); await dialog.getByRole('alert').getByText(/Input should be less than or equal to 1000000/).waitFor();
    assert.deepEqual(pricingSettings.model_prices, changedPrices, 'a 422 leaves the saved document untouched');
    // Capability-only entry (no prices at all) and reasoning mode / effort coupling.
    await dialog.locator('[name=input]').fill('');
    await dialog.locator('[name=context_tokens]').fill('200000');
    await dialog.locator('[name=max_output_tokens]').fill('64000');
    await dialog.locator('input[name=input_modalities][value=text]').check();
    await dialog.locator('input[name=input_modalities][value=image]').check();
    await dialog.locator('input[name=output_modalities][value=text]').check();
    await dialog.locator('input[name=reasoning_efforts][value=low]').check();
    await dialog.locator('input[name=reasoning_efforts][value=high]').check();
    assert.equal(await dialog.locator('select[name=reasoning_mode]').inputValue(), 'supported', 'checking an effort sets reasoning mode to supported');
    await dialog.locator('select[name=reasoning_mode]').selectOption('unsupported');
    assert.equal(await dialog.locator('input[name=reasoning_efforts]:checked').count(), 0, 'selecting unsupported unchecks all effort checkboxes');
    assert.equal(await dialog.locator('input[name=reasoning_efforts]:disabled').count(), 6, 'selecting unsupported disables all effort checkboxes');
    await dialog.locator('select[name=reasoning_mode]').selectOption('supported');
    await dialog.locator('input[name=reasoning_efforts][value=low]').check();
    await dialog.locator('input[name=reasoning_efforts][value=high]').check();
    await submitPricing(); await priceCard.getByText('fixture-empty', { exact: true }).waitFor();
    const capOnly = {
      input: null, output: null, cache_read: null, cache_write: null,
      context_tokens: 200000, max_output_tokens: 64000,
      input_modalities: ['text', 'image'], output_modalities: ['text'],
      reasoning_efforts: ['low', 'high'], supports_reasoning: true,
    };
    const withCapOnly = { ...changedPrices, 'fixture-empty': capOnly };
    assert.deepEqual(lastPricingPut().model_prices, withCapOnly, 'capability-only model info saves without any prices');
    const capRow = supplementRow('fixture-empty');
    assert.equal(await capRow.locator('details').evaluate(node => node.open), false, 'supplement rows start collapsed');
    assert.equal(await capRow.locator('details .detail-item').first().isVisible(), false, 'collapsed rows hide the detail grid');
    await expandSupplement(capRow);
    assert.deepEqual(await capRow.locator('.supplement-detail dt').allTextContents(), ['单价 ($ / 1M)', '上下文 / 最大输出', '模态', '思考强度'], 'expanded rows keep all four info groups');
    assert.deepEqual(await capRow.locator('.supplement-detail dd').allTextContents(), ['—', '200K / 64K', '文本 图片 → 文本', 'low / high']);
    await openCosts(); await page.reload(); await costCard.getByText('0.83333333', { exact: true }).waitFor();
    // A newly inserted cost may shift the index of the item about to be deleted.
    const monthly = { name: '存储', period: 'month', amount: '8.00' };
    pricingSettings.cost_items.unshift(monthly);
    const confirmation = page.waitForEvent('dialog');
    await costCard.locator('tr').filter({ hasText: cost.name }).getByRole('button', { name: '删除' }).click();
    assert((await confirmation).message().includes(cost.name));
    await costCard.getByText(monthly.name, { exact: true }).waitFor();
    assert.deepEqual(lastPricingPut(), { cost_items: [monthly, annual], model_prices: withCapOnly });
    assert.equal(await costCard.getByText(cost.name, { exact: true }).count(), 0);
    // Another administrator saved between the editor's read and its write: the stale version is
    // refused with a readable reason, the editor stays open and the other change survives.
    await costCard.getByRole('button', { name: '新增成本项' }).click();
    await dialog.getByLabel('名称', { exact: true }).fill('并发冲突');
    await category.selectOption('servers');
    await dialog.getByLabel('原币金额').fill('1');
    pricingConflict = true;
    await submitPricing(); await dialog.getByRole('alert').getByText('定价设置已被其他管理员修改，请重新打开页面后重试').waitFor();
    assert.equal(await dialog.getByRole('button', { name: '保存', exact: true }).isEnabled(), true, 'a refused write leaves the editor usable');
    const staleWrite = writes.filter(w => w.path.endsWith('/pricing-settings') && w.method === 'PUT').at(-1);
    assert.match(staleWrite.ifMatch, /^"[0-9a-f]{32}"$/, 'the write carries the tag of the version it read');
    assert(staleWrite.body.cost_items.some(item => item.name === '并发冲突'));
    assert(!pricingSettings.cost_items.some(item => item.name === '并发冲突'), 'the refused edit never replaced the stored document');
    assert(pricingSettings.cost_items.some(item => item.name === '他人新增'), 'the other administrator\'s edit survives');
    await dialog.getByRole('button', { name: '取消', exact: true }).click();
    // Mixed entry (price + capabilities) + per-row 刷新同步 (unchanged / updated / 502 error / removed).
    await openPrices(); await addPrice.click(); await chooseModel.selectOption('fixture-other');
    await dialog.locator('[name=input]').fill('1.75');
    await dialog.locator('[name=context_tokens]').fill('400000');
    await dialog.locator('[name=max_output_tokens]').fill('128000');
    await submitPricing(); await priceCard.getByText('fixture-other', { exact: true }).waitFor();
    assert.deepEqual(lastPricingPut().model_prices, { ...withCapOnly, 'fixture-other': { input: '1.75', output: null, cache_read: null, cache_write: null, context_tokens: 400000, max_output_tokens: 128000, input_modalities: null, output_modalities: null, reasoning_efforts: null, supports_reasoning: null } }, 'saving mixed entry uses the selected model name');
    const otherRow = supplementRow('fixture-other');
    await expandSupplement(otherRow);
    assert.deepEqual((await otherRow.locator('.supplement-detail dd').allTextContents()).slice(0, 2), ['输入 1.75', '400K / 128K']);
    // 1) unchanged -> toast, no page reload
    syncModelMode = 'unchanged';
    requests.length = 0;
    await otherRow.getByRole('button', { name: '刷新同步', exact: true }).click();
    await page.getByText('官方目录暂未公布「fixture-other」的补录项，已保留当前补录', { exact: true }).waitFor();
    assert.deepEqual(requests.map(r => r.method + ' ' + r.path), ['POST /pricing-settings/sync-model'], 'unchanged sync does not reload page');
    assert.match(writes.at(-1).ifMatch, /^"[0-9a-f]{32}"$/, 'sync-model sends current If-Match ETag');
    // 2) updated -> toast, repaints only this card and keeps the expanded state
    syncModelMode = 'updated';
    await otherRow.getByRole('button', { name: '刷新同步', exact: true }).click();
    await page.getByText('「fixture-other」已同步官方信息，保留官方缺失项', { exact: true }).waitFor();
    await otherRow.getByText('— / 128K', { exact: true }).waitFor();
    assert.equal(await otherRow.locator('details').evaluate(node => node.open), true, 'a sync repaint keeps the row expanded');
    // 3) 502 error -> error toast, local entry untouched
    syncModelMode = 'error';
    await otherRow.getByRole('button', { name: '刷新同步', exact: true }).click();
    await page.getByText('官方模型库刷新失败，未能获取最新官方信息，已保留当前补录', { exact: true }).waitFor();
    assert.equal(await otherRow.count(), 1, '502 sync failure keeps local entry untouched');
    // 4) removed -> toast, reloads and removes row
    syncModelMode = 'removed';
    await otherRow.getByRole('button', { name: '刷新同步', exact: true }).click();
    await page.getByText('「fixture-other」官方信息已收录，已切换为官方数据', { exact: true }).waitFor();
    await priceCard.getByText('fixture-alpha', { exact: true }).waitFor();
    assert.equal(await otherRow.count(), 0, 'removed sync switches to official data and removes row');
    syncModelMode = 'unchanged';
    catalogCoverage = 'unavailable';
    await addPrice.click(); await dialog.getByText('价格库暂不可用，暂时无法补录官方信息', { exact: true }).waitFor();
    assert.equal(await savePrice.isDisabled(), true);
    await dialog.getByRole('button', { name: '取消', exact: true }).click();
    catalogCoverage = 'ok'; catalogFailed = true;
    await addPrice.click(); await dialog.getByText('模型清单读取失败：模型清单请求失败', { exact: true }).waitFor();
    assert.equal(await savePrice.isDisabled(), true);
    await dialog.getByRole('button', { name: '取消', exact: true }).click(); catalogFailed = false;
    // Compact supplement rows: a fixed page of three, expandable details, and client-side paging
    // that neither re-reads the server nor repaints the neighbouring cards.
    const longModel = `fixture-long-${'x'.repeat(120)}`;
    pricingSettings.model_prices = {
      'fixture-alpha': { input: '2.00', output: '4.25', cache_read: null, cache_write: null },
      'fixture-beta': { input: '1.00', output: '4.25', cache_read: null, cache_write: null },
      'fixture-gamma': { input: null, output: null, cache_read: null, cache_write: null, context_tokens: 200000 },
      [longModel]: { input: '3.50', output: null, cache_read: null, cache_write: null },
    };
    // Already on #costs: a same-fragment navigation would not re-read this fixture.
    await page.reload();
    await priceCard.getByText('显示第 1 到 3 条，共 4 条', { exact: true }).waitFor();
    assert.equal(await priceCard.locator('.supplement-row').count(), 3, 'the first page shows exactly three rows');
    assert.deepEqual(await priceCard.locator('.table-page-nav button').evaluateAll(nodes => nodes.map(node => node.getAttribute('aria-label') || node.textContent)), ['上一页', '1', '2', '下一页']);
    assert.deepEqual(await priceCard.locator('.supplement-row details').evaluateAll(nodes => nodes.map(node => node.open)), [false, false, false], 'the detail grids start collapsed');
    assert.equal(await priceCard.getByRole('combobox', { name: '每页条数' }).count(), 0, 'the supplement page size is fixed');
    const groupCosts = pricing.locator('.helper-gc');
    assert.equal(await groupCosts.getByRole('button', { name: '编辑分组成本' }).count(), 0);
    await groupCosts.getByLabel('选择分组').selectOption('2');
    await groupCosts.getByRole('checkbox', { name: /OpenAI/ }).check();
    await groupCosts.getByLabel(/OpenAI 在本组/).fill('60');
    await groupCosts.getByText('本组折合月费：¥180.00').waitFor();
    const costDraft = await groupCosts.getByLabel(/OpenAI 在本组/).elementHandle();
    confirmDialogs = false;
    await gotoPage('pricing'); assert.equal(await costDraft.inputValue(), '60', 'an in-page jump preserves the allocation draft');
    const leaveCosts = page.waitForEvent('dialog'); await page.locator('#navigation [href="#rules"]').click();
    assert.match((await leaveCosts).message(), /未保存/); confirmDialogs = true;
    requests.length = 0;
    await pricing.getByRole('button', { name: '编辑折算基准' }).click();
    await dialog.locator('input[name=credits_per_cny]').fill('11');
    await dialog.getByRole('button', { name: '保存', exact: true }).click();
    await pricing.locator('.detail-grid dd').getByText('11', { exact: true }).waitFor();
    assert.deepEqual(requests.map(r => `${r.method} ${r.path}`).sort(), ['GET /analytics/models', 'GET /price-comparison', 'PUT /price-comparison']);
    assert.equal(await costDraft.inputValue(), '60', 'editing the basis leaves the allocation draft intact');
    requests.length = 0;
    await supplementRow('fixture-alpha').locator('.supplement-summary').click();
    await priceCard.getByRole('button', { name: '下一页', exact: true }).click();
    await priceCard.getByText('显示第 4 到 4 条，共 4 条', { exact: true }).waitFor();
    assert.equal(await priceCard.locator('.supplement-row').count(), 1);
    assert.equal(await priceCard.locator('.table-page-nav [aria-current="page"]').textContent(), '2');
    await page.waitForTimeout(150);
    assert.deepEqual(requests.map(r => r.method + ' ' + r.path), [], 'paging the supplements makes no requests');
    assert(await costDraft.evaluate(node => node.isConnected), 'paging leaves the cost editor untouched');
    assert.equal(await priceCard.locator('.supplement-row').filter({ hasText: 'fixture-alpha' }).count(), 0, 'paging replaces the rows instead of appending');
    const longRow = supplementRow(longModel);
    await expandSupplement(longRow);
    assert.deepEqual(await longRow.locator('.supplement-detail dd').allTextContents(), ['输入 3.50', '—', '—', '—'], 'a price-only entry fills the other groups with placeholders');
    // A long name on a narrow dark phone wraps inside the card together with its actions and pager.
    await page.setViewportSize({ width: 320, height: 844 });
    await page.evaluate(() => document.documentElement.classList.add('dark'));
    await page.waitForTimeout(250);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'paged supplements do not overflow the page at 320px');
    const supplementGeometry = await longRow.evaluate(node => {
      const card = node.closest('.card').getBoundingClientRect();
      return { cardRight: card.right,
        nameRight: node.querySelector('.supplement-name').getBoundingClientRect().right,
        actionsRight: node.querySelector('.supplement-actions').getBoundingClientRect().right,
        pagerRight: node.closest('.card').querySelector('.table-page-nav').getBoundingClientRect().right };
    });
    for (const [part, right] of [['name', supplementGeometry.nameRight], ['actions', supplementGeometry.actionsRight], ['pager', supplementGeometry.pagerRight]]) {
      assert(right <= supplementGeometry.cardRight + 0.5, `the long row's ${part} stays inside the card at 320px (${right} > ${supplementGeometry.cardRight})`);
    }
    await page.screenshot({ path: path.join(directory, 'pricing-supplements-mobile-dark.png'), fullPage: true });
    await page.evaluate(() => document.documentElement.classList.remove('dark'));
    await page.setViewportSize({ width: 1280, height: 1000 });
    // Deleting the only row of the last page falls back to the rows that are left.
    await longRow.getByRole('button', { name: '删除' }).click();
    await priceCard.getByText('fixture-gamma', { exact: true }).waitFor();
    assert.equal(await priceCard.locator('.supplement-row').count(), 3, 'deleting the last page falls back to the remaining rows');
    assert.equal(await priceCard.locator('.table-pagination').count(), 0, 'three remaining rows fit one page and hide the pager');
    assert.equal(await supplementRow(longModel).count(), 0);
    // Adding lands on the page that shows the new entry; editing appends the entry and follows it there.
    await addPrice.click(); await chooseModel.selectOption('fixture-other');
    await dialog.locator('[name=input]').fill('1.75');
    await submitPricing(); await dialog.waitFor({ state: 'hidden' });
    await priceCard.getByText('显示第 4 到 4 条，共 4 条', { exact: true }).waitFor();
    assert.equal(await priceCard.locator('.table-page-nav [aria-current="page"]').textContent(), '2', 'adding a supplement moves to the page that shows it');
    assert.equal(await supplementRow('fixture-other').count(), 1);
    await priceCard.locator('.table-page-nav').getByRole('button', { name: '1', exact: true }).click();
    await priceCard.getByText('显示第 1 到 3 条，共 4 条', { exact: true }).waitFor();
    await supplementRow('fixture-alpha').getByRole('button', { name: '编辑' }).click();
    await dialog.locator('[name=output]').fill('5.00');
    await submitPricing(); await dialog.waitFor({ state: 'hidden' });
    await priceCard.getByText('显示第 4 到 4 条，共 4 条', { exact: true }).waitFor();
    assert.equal(await priceCard.locator('.table-page-nav [aria-current="page"]').textContent(), '2', 'editing a supplement follows it to its new position at the end');
    assert.deepEqual(await priceCard.locator('.supplement-row .supplement-name').allTextContents(), ['fixture-alpha'], 'the edited row is appended last');
    assert.equal(await groupCosts.getByLabel(/OpenAI 在本组/).inputValue(), '60', 'paging, creating and editing preserve the cost draft');
    await groupCosts.getByRole('button', { name: '保存', exact: true }).click();
    await page.waitForFunction(() => document.querySelector('.helper-gc .gc-group') && !document.querySelector('.helper-gc .gc-group').disabled);
    await pricing.getByRole('link', { name: '查看分组回本' }).click();
    await modelsCard.getByText('比较范围：公开备用 · 2026-11-01 至 2026-11-30 · 全组用户的余额扣费', { exact: true }).waitFor();
    assert.equal(await modelGroup.inputValue(), '2', 'saving group 2 shows group 2 statistics');
    assert.deepEqual(groupSnapshot.allocations[0].platforms, [{ platform: 'openai', percent: '60' }]);
    await openCosts();
    await costCard.getByRole('button', { name: '新增成本项' }).click();
    await category.selectOption('custom_hosting'); await dialog.getByRole('button', { name: '停用当前分类' }).click();
    await page.waitForFunction(() => !document.querySelector('#editor option[value=custom_hosting]'));
    assert.equal(await category.inputValue(), ''); await category.selectOption('network');
    await dialog.getByLabel('名称', { exact: true }).fill('内部合同名称');
    const recurring = dialog.getByLabel('每月自动记账'); assert.ok(await recurring.isDisabled());
    await dialog.getByLabel('原币金额').fill('12.34'); await recurring.check();
    await dialog.getByLabel('每月记账日').selectOption('15'); await dialog.getByText('下次记账：2026-12-15 · ¥12.34').waitFor();
    assert.ok(await dialog.getByLabel('支付日期').isDisabled()); await submitPricing();
    await costCard.getByText('内部合同名称', { exact: true }).waitFor();
    const template = lastPricingPut().cost_items.find(item => item.name === '内部合同名称');
    assert.deepEqual([template.category, template.recurring, template.billing_day, template.original_amount, template.paid_at], ['network', true, 15, '12.34', null]);
    await costCard.getByRole('button', { name: '新增成本项' }).click();
    await dialog.getByLabel('周期').selectOption('year'); await category.selectOption('subscription');
    await dialog.getByLabel('名称', { exact: true }).fill('年度订阅');
    await dialog.getByLabel('原币金额').fill('1500');
    await submitPricing(); assert.ok(await dialog.getByLabel('订阅平台（公开）').evaluate(s => s.validity.valueMissing));
    await dialog.getByLabel('订阅平台（公开）').selectOption('openai'); await dialog.getByLabel('每年自动记账').check();
    await dialog.getByLabel('续费月份').selectOption('6'); await dialog.getByLabel('续费日', { exact: true }).selectOption('15');
    await dialog.getByText('下次记账：2027-06-15 · ¥1500').waitFor(); await submitPricing();
    const annualRow = costCard.locator('tr').filter({ hasText: '年度订阅' });
    await annualRow.getByText('每年 6 月 15 日').waitFor(); await annualRow.getByText('官方订阅 · OpenAI').waitFor();
    await annualRow.getByRole('button', { name: '编辑' }).click();
    await dialog.getByText('下次记账：2027-06-15 · ¥1500').waitFor();
    assert.equal(await dialog.getByLabel('订阅平台（公开）').inputValue(), 'openai');
    await dialog.getByLabel('每年自动记账').uncheck(); await submitPricing(); await dialog.waitFor({ state: 'hidden' });
    const disabled = lastPricingPut().cost_items.find(item => item.name === '年度订阅');
    assert.deepEqual([disabled.period, disabled.recurring, disabled.billing_month, disabled.subscription_platform, disabled.paid_at], ['year', false, 6, 'openai', null]);
    await page.setViewportSize({ width: 390, height: 844 }); await page.evaluate(() => document.documentElement.classList.add('dark'));
    await page.goto(origin + '/_helper/setup#analytics'); await page.locator('.helper-gallery-admin-catalog').waitFor(); await page.waitForLoadState('networkidle');
    assert.equal(await page.locator('#main .benchmark-form, #main .secondary-analytics').count(), 0);
    await fpRow(12).waitFor();
    await fp.getByLabel('指纹验证状态').selectOption('isolated');
    assert(await fp.locator('.table-wrap').evaluate(node => node.scrollWidth <= node.clientWidth));
    await fp.screenshot({ path: path.join(directory, 'fingerprints-mobile-dark.png') });
    await page.screenshot({ path: path.join(directory, 'analytics-mobile-dark.png'), fullPage: true });

    // Legacy hashes: automation configuration stays in rules; the relocated history keeps a deep link.
    await page.setViewportSize({ width: 1280, height: 1000 });
    await page.goto(origin + '/_helper/setup#settlements'); await records.locator('table').waitFor();
    assert.equal(await page.getByRole('link', { name: '排名与奖励', exact: true }).getAttribute('aria-current'), 'page', 'legacy #settlements opens 排名与奖励');
    requests.length = 0; await page.goto(origin + '/_helper/setup#automations'); await automationsSection.getByText('旧月度奖励规则', { exact: true }).waitFor(); await page.waitForLoadState('networkidle');
    const monthlyCount = automations.filter(item => ['monthly_rewards', 'balance_below_usage'].includes(item.type)).length;
    assert.equal(await automationsSection.getByRole('button', { name: '预览 / 执行', exact: true }).count(), monthlyCount, 'automation configuration and preview stay in rules; hidden legacy rows offer none');
    assert.deepEqual(statisticsRequests(), [], 'legacy #automations stays on rule configuration without requesting history or metrics');
    await page.setViewportSize({ width: 1280, height: 1000 }); await page.goto(origin + '/host');
    const embedded = page.frameLocator('iframe'); await embedded.locator('.module-tools').first().waitFor();
    assert.equal(await embedded.locator('.page-head, main h1').count(), 0, 'embedded console has no page-head or duplicate title');
    assert.equal(await embedded.locator('main').getAttribute('aria-label'), '功能与菜单', 'embedded console preserves accessible landmark name');
    await page.evaluate(() => { document.querySelector('iframe').contentWindow.location.hash = 'menu'; });
    const reference = await page.locator('.native-reference button').evaluate(node => { const s = getComputedStyle(node); return { font: s.fontSize, line: s.lineHeight, family: s.fontFamily, padX: s.paddingLeft, padY: s.paddingTop, radius: s.borderRadius }; });
    const actual = await embedded.getByRole('button', { name: '保存域名', exact: true }).evaluate(node => { const s = getComputedStyle(node); return { font: s.fontSize, line: s.lineHeight, family: s.fontFamily, padX: s.paddingLeft, padY: s.paddingTop, radius: s.borderRadius }; });
    assert.deepEqual(actual, reference, 'embedded buttons exactly match pinned native .btn typography and shape');
    const nativeInput = await page.locator('.native-reference input').evaluate(node => { const s = getComputedStyle(node); return { font: s.fontSize, line: s.lineHeight, family: s.fontFamily, padX: s.paddingLeft, padY: s.paddingTop, radius: s.borderRadius, height: node.getBoundingClientRect().height }; });
    const embeddedInput = await embedded.locator('[name=public_origin]').evaluate(node => { const s = getComputedStyle(node); return { font: s.fontSize, line: s.lineHeight, family: s.fontFamily, padX: s.paddingLeft, padY: s.paddingTop, radius: s.borderRadius, height: node.getBoundingClientRect().height }; });
    assert.deepEqual(embeddedInput, nativeInput, 'embedded form inputs exactly match pinned native .input');
    assert.equal(await embedded.locator('html').evaluate(node => getComputedStyle(node).fontSize), '16px');
    assert.equal(await embedded.locator('.embed-shell').evaluate(node => getComputedStyle(node).paddingLeft), '0px', 'embedded console avoids duplicated surrounding padding');
    await page.screenshot({ path: path.join(directory, 'modules-iframe-native.png'), fullPage: true });
    await page.evaluate(() => document.body.style.zoom = '2');
    await page.waitForTimeout(250);
    const zoomed = await embedded.getByRole('button', { name: '保存域名', exact: true }).evaluate(node => node.getBoundingClientRect().height);
    const nativeZoomed = await page.locator('.native-reference button').evaluate(node => node.getBoundingClientRect().height);
    assert(Math.abs(zoomed - nativeZoomed / 2) < 1, `browser zoom keeps iframe CSS controls at native rem sizes: iframe=${zoomed}, native=${nativeZoomed}`);
    await page.evaluate(() => { document.querySelector('iframe').contentWindow.location.hash = 'modules'; });
    assert.equal(await embedded.locator('.helper-switch').first().locator('span').last().evaluate(node => getComputedStyle(node).whiteSpace), 'nowrap');
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)); await page.screenshot({ path: path.join(directory, 'modules-iframe-zoom.png'), fullPage: true });
    await page.evaluate(() => { document.querySelector('iframe').contentWindow.location.hash = 'rewards'; });
    await embedded.locator('main tbody tr').first().waitFor(); assert.equal(await embedded.locator('#rewards-settlements').count(), 1);
    assert.equal(await embedded.locator('main').getAttribute('aria-label'), '排名与奖励', 'embedded console names #rewards after its tab without a duplicate heading');
    assert.equal(await embedded.locator('.page-head, main h1').count(), 0);
    assert.equal(await embedded.locator('#navigation .nav-item').count(), 8, 'embedded console offers the same eight tabs');
    await page.goto(origin + '/_helper/setup#operations');
    await page.locator('.ov-table').waitFor();
    assert((await page.locator('.helper-ops').textContent()).includes('200.00'));
    await page.locator('.ov-table tbody tr').filter({ hasText: '19:07' }).getByRole('button', { name: '编辑' }).click();
    assert.deepEqual(await dialog.locator('form').evaluate(form => ['date', 'paid_time'].map(name =>
      [form.elements[name].readOnly, new FormData(form).get(name)])), [[true, '2026-11-01'], [true, '19:07']]);
    await dialog.getByRole('button', { name: '取消' }).click();
    await page.getByRole('button', { name: '记一笔', exact: true }).click();
    const discountedInput = page.locator('#editor [name=discounted_amount]');
    assert.equal(await discountedInput.evaluate(node => node.closest('.field').hidden && node.disabled), true, 'income hides and disables the discounted amount');
    await dialog.getByText('按凭证填写实际收到的原币金额。美元按折算基准换算成人民币入账。', { exact: true }).waitFor();
    await page.locator('#editor [name=amount]').fill('0.01');
    await dialog.getByText('留空自动填入保存时的站点时间。', { exact: true }).waitFor();
    assert.equal(await dialog.getByLabel(/支付时间/).inputValue(), '', 'time is determined at save, not on opening the dialog');
    await dialog.getByLabel(/支付时间/).fill('00:07');
    await dialog.getByLabel(/备注（公开）/).fill('充值记录');
    await page.locator('#editor').getByRole('button', { name: '保存', exact: true }).click();
    await page.locator('.ov-table').getByText('¥0.01', { exact: true }).waitFor();
    const recorded = writes.filter(w => w.path === '/_helper/api/admin/operations/entries' && w.method === 'POST').at(-1).body;
    assert.deepEqual([recorded.paid_time, recorded.note], ['00:07', '充值记录']);
    assert.equal('discounted_amount' in recorded, false, 'income never carries a discounted amount');
    // An expense may carry a discounted amount in the same original currency; blank means no discount.
    await page.getByRole('button', { name: '记一笔', exact: true }).click();
    await dialog.locator('[name=direction]').selectOption('expense'); await dialog.locator('[name=category]').selectOption('servers');
    assert.equal(await discountedInput.evaluate(node => !node.closest('.field').hidden && !node.disabled), true, 'expense shows the discounted amount');
    await dialog.getByText(/原币金额按凭证填写折扣前原价.*在折扣后金额填写同币种实际支付金额/).waitFor();
    await dialog.locator('[name=amount]').fill('20'); await discountedInput.fill('15');
    await dialog.getByRole('button', { name: '保存', exact: true }).click(); await dialog.waitFor({ state: 'hidden' });
    assert.equal(writes.filter(w => w.path === '/_helper/api/admin/operations/entries' && w.method === 'POST').at(-1).body.discounted_amount, '15', 'a filled discounted amount is sent as written');
    await page.getByRole('button', { name: '记一笔', exact: true }).click();
    await dialog.locator('[name=direction]').selectOption('expense'); await dialog.locator('[name=category]').selectOption('servers');
    await dialog.locator('[name=amount]').fill('20');
    await dialog.getByRole('button', { name: '保存', exact: true }).click(); await dialog.waitFor({ state: 'hidden' });
    const blankExpense = writes.filter(w => w.path === '/_helper/api/admin/operations/entries' && w.method === 'POST').at(-1).body;
    assert.equal(blankExpense.paid_time, null, 'a blank payment time lets the server stamp the booking in the site timezone');
    assert.equal(blankExpense.discounted_amount, null, 'a blank discounted amount on an expense is sent as null');
    assert.equal(Object.hasOwn(blankExpense, 'discounted_amount'), true);
    await page.getByRole('button', { name: '记一笔', exact: true }).click();
    await dialog.locator('[name=direction]').selectOption('expense'); await discountedInput.fill('15');
    await dialog.locator('[name=direction]').selectOption('income');
    assert.equal(await discountedInput.evaluate(node => node.closest('.field').hidden && node.disabled && node.value === ''), true, 'switching back to income hides, disables and clears the field');
    await dialog.locator('[name=amount]').fill('5');
    await dialog.getByRole('button', { name: '保存', exact: true }).click(); await dialog.waitFor({ state: 'hidden' });
    assert.equal('discounted_amount' in writes.filter(w => w.path === '/_helper/api/admin/operations/entries' && w.method === 'POST').at(-1).body, false, 'income never sends the key even after an expense draft');
    await page.getByRole('button', { name: '记一笔', exact: true }).click();
    await dialog.locator('[name=direction]').selectOption('expense'); await dialog.locator('[name=category]').selectOption('subscription');
    const publicPlatform = dialog.getByLabel('订阅平台（公开）');
    await publicPlatform.selectOption('zhipu'); await dialog.locator('[name=amount]').fill('46.43');
    await dialog.getByRole('button', { name: '保存', exact: true }).click(); await dialog.waitFor({ state: 'hidden' });
    assert.deepEqual([cashRows.at(-1).category, cashRows.at(-1).subscription_platform], ['subscription', 'zhipu']);
    unverified = true;
    await page.evaluate(() => { document.body.style.zoom = ''; sessionStorage.removeItem('helper_setup_session'); });
    await page.goto(origin + '/_helper/setup#rules');
    await page.getByText('已绑定 · 待验证', { exact: true }).first().waitFor();
    assert.equal(await page.locator('#connection-url').evaluate(node => node.readOnly), true, 'bound-unverified locks URL input');
    assert.equal(await page.locator('#connect').textContent(), '验证管理员身份');
    unverified = false;

    // The minute reader and the balance deadline, observed on a page with a controlled clock: about
    // one combined read per minute while visible, none while hidden, a recharge lifts the tint on
    // the next read without any manual clear, and an expired mark still ends at its own server-given
    // deadline even while every re-read is failing.
    await page.close();
    requests.length = 0;
    resetMarkState();
    const clockPage = await browser.newPage({ viewport: { width: 1280, height: 1000 }, locale: 'zh-CN' });
    clockPage.on('pageerror', error => errors.push(error.message));
    clockPage.on('console', item => { if (item.type() === 'error' && !/Failed to load resource/.test(item.text())) errors.push(item.text()); });
    await clockPage.clock.install();
    await clockPage.addInitScript(() => {
      sessionStorage.setItem('helper_setup_session', 'fixture-only');
      let hidden = false;
      Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden });
      window.__setHidden = value => { hidden = Boolean(value); document.dispatchEvent(new Event('visibilitychange')); };
    });
    await clockPage.goto(origin + '/_helper/setup#users');
    const clockLow = clockPage.locator('#main tbody tr').filter({ has: clockPage.getByText('low@example.test', { exact: true }) });
    const clockReads = () => requests.filter(r => r.method === 'GET' && r.path === '/users' && r.search.includes('with_marks=true'));
    // In-page polling timers are frozen by the fake clock, so assertions poll from Node in real time.
    const until = async (check, message) => {
      for (let tries = 0; tries < 100; tries++) { if (await check()) return; await new Promise(resolve => setTimeout(resolve, 25)); }
      assert.fail(message);
    };
    await until(async () => (await clockLow.getAttribute('data-tone')) === 'green', 'the low-balance row loads tinted green');
    assert.equal(clockReads().length, 1, 'the clock page loads the list in one combined read');
    // Each step of 61 seconds contains exactly one minute-boundary: one read per minute, no more.
    for (let minute = 0; minute < 3; minute++) {
      const minuteRead = clockPage.waitForResponse(response => response.url().includes('/users?with_marks=true'));
      await clockPage.clock.runFor(61000);
      await minuteRead;
    }
    assert.equal(clockReads().length, 4, 'about one combined read per minute while the list is visible');
    await clockPage.evaluate(() => window.__setHidden(true));
    await clockPage.clock.runFor(3 * 61000);
    await new Promise(resolve => setTimeout(resolve, 200));
    assert.equal(clockReads().length, 4, 'a backgrounded tab never re-reads the list');
    // A recharge lifts the tint on the next read: the server simply stops flagging the user, and the
    // row follows without a manual clear and without reopening the page.
    delete balanceFlags[6];
    const rechargeRead = clockPage.waitForResponse(response => response.url().includes('/users?with_marks=true'));
    await clockPage.evaluate(() => window.__setHidden(false));
    await rechargeRead;
    await until(async () => (await clockLow.getAttribute('data-tone')) === null, 'a recharged user loses the tint on the next read');
    assert.equal(await clockLow.locator('.user-marks .pill').count(), 0);
    // The condition returning flags the user again. The served expiry is pinned against the page's
    // own clock before the adopting read, so the deadline below is exact: two failing minutes stay
    // inside it (61 + 59 + 59 = 179 < 200), and the last step crosses it.
    balanceFlags[6] = { tone: 'green', balance: '1', spent: '3', flag: 'flag-6-z' };
    balanceExpiryAt = new Date(await clockPage.evaluate(() => Date.now()) + 200000).toISOString();
    const relapseRead = clockPage.waitForResponse(response => response.url().includes('/users?with_marks=true'));
    await clockPage.clock.runFor(61000);
    await relapseRead;
    await until(async () => (await clockLow.getAttribute('data-tone')) === 'green', 'a later read flags the user again');
    // Re-reads now fail for the whole of the mark's remaining life: the tint outlives every one of
    // them — but not the line. Past the server-given deadline the row goes plain while reads still fail.
    failCombined = true;
    await clockPage.clock.runFor(59000);
    await new Promise(resolve => setTimeout(resolve, 200));
    assert.equal(await clockLow.getAttribute('data-tone'), 'green', 'one failing minute never untints a live mark');
    await clockPage.clock.runFor(59000);
    await new Promise(resolve => setTimeout(resolve, 200));
    assert.equal(await clockLow.getAttribute('data-tone'), 'green', 'failing re-reads never untint a live mark');
    await clockPage.clock.runFor(61000);
    await until(async () => (await clockLow.getAttribute('data-tone')) === null
      && await clockLow.getByRole('button', { name: '清除余额标记', exact: true }).count() === 0, 'an expired mark ends at its deadline even while re-reads fail, offering no clear');
    balanceExpiryAt = null;
    // Reads recovering brings the live episode back exactly as the server states it.
    failCombined = false;
    balanceExpiryAt = new Date(await clockPage.evaluate(() => Date.now()) + 3 * 60000).toISOString();
    const recoveryRead = clockPage.waitForResponse(response => response.url().includes('/users?with_marks=true'));
    await clockPage.clock.runFor(61000);
    await recoveryRead;
    balanceExpiryAt = null;
    await until(async () => (await clockLow.getAttribute('data-tone')) === 'green', 'a recovered read restores the live mark');
    await clockPage.close();

    assert(resources.length >= 9 && resources.every(item => item.status === 200)); assert.deepEqual(errors, []);
    assert(writes.some(item => item.path.endsWith('/menu-settings') && item.method === 'PUT')); assert(writes.some(item => item.path.endsWith('/menu-settings/sync')));
    console.log(JSON.stringify({ passed: true, screenshots: directory, nativeButton: reference, nativeInput, tableStyle, checks: ['horizontal switches at320/390', 'native iframe typography and zoom', 'table and modal metrics', 'local SVG assets', 'origin draft/save/autodetect', 'explicit verified sync/errors', 'user/admin placement per page with unconfirmed-save restore', 'official reference-price switch', 'slow, denied and failed cards stay independent', 'pinned first column, fixed column order and per-card paging for metric tables', 'rules and 智商检测 request no history or metrics', 'legacy #settlements and #automations hashes', 'embedded #rewards console', 'native controls remain interactive'] }, null, 2));
  } finally { holdCompatibility = false; for (const response of [...pendingMetrics, ...pendingCompatibility]) { try { response.end('{}'); } catch (_) { /* already answered */ } } await browser.close(); await new Promise(resolve => server.close(resolve)); }
})().catch(error => { console.error(error); process.exitCode = 1; });
