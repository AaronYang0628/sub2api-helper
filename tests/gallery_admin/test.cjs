/* Offline regression for saved group records, explicit editing and shared jobs. */
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const http = require('node:http');
const { randomBytes, createHash } = require('node:crypto');
const os = require('node:os');
const path = require('node:path');
const { createRequire } = require('node:module');
const root = path.resolve(__dirname, '../..');
const { chromium } = createRequire(path.join(root, 'ui/package.json'))(process.env.HELPER_PLAYWRIGHT_PATH || 'playwright-core');
const malicious = '<img src=x onerror=window.PWNED=1>';
const configs = new Map([
  [1, { config_id: 1, group_id: 1, name: malicious, model: 'old-model', key_id: 10, api_format: 'chat', interval_minutes: 30, enabled: false, prompt: '只返回完整 SVG 作品。', running: false }],
  [2, { config_id: 2, group_id: 2, name: '已撤销 Key 的分组', model: 'kept-model', key_id: 20, api_format: 'responses', reasoning_effort: 'high', interval_minutes: 30, enabled: true, prompt: '保留的创作提示词', running: false }],
  // Pairs only an older release could have saved: a stored ``none`` beside ``default`` on one setup.
  // Like the real API, the fixture reports the converted level and names the conflict instead of ``none``.
  [61, { config_id: 61, group_id: 1, name: '旧关闭档位', model: 'legacy-model', key_id: 10, api_format: 'chat', reasoning_effort: 'none', interval_minutes: 30, enabled: true, running: false }],
  [62, { config_id: 62, group_id: 1, name: '同组默认档位', model: 'legacy-model', key_id: 10, api_format: 'chat', reasoning_effort: 'default', interval_minutes: 30, enabled: true, running: false }],
  [63, { config_id: 63, group_id: 1, name: '待对比的旧档位', model: 'second-legacy-model', key_id: 10, api_format: 'chat', reasoning_effort: 'none', interval_minutes: 30, enabled: false, running: false }],
  [64, { config_id: 64, group_id: 1, name: '待对比的默认档位', model: 'second-legacy-model', key_id: 10, api_format: 'chat', reasoning_effort: 'default', interval_minutes: 30, enabled: false, running: false }],
  [65, { config_id: 65, group_id: 1, name: '待删除对照的旧档位', model: 'third-legacy-model', key_id: 10, api_format: 'chat', reasoning_effort: 'none', interval_minutes: 30, enabled: false, running: false }],
  [66, { config_id: 66, group_id: 1, name: '待删除的对照配置', model: 'third-legacy-model', key_id: 10, api_format: 'chat', reasoning_effort: 'default', interval_minutes: 30, enabled: false, running: false }],
]);
// Like the real API: a setup saved before the output budget existed reports the one it was created with.
for (const config of configs.values()) config.max_output_tokens = 8192;
const upstreamGroups = [1, 2, 3, 4].map(id => ({ id, name: `官方分组 ${id}`, platform: ['zhipu', null, 'openai', 'gemini'][id - 1], status: 'active' }));
let keys = [{ id: 10, name: 'Primary team key', group_id: 1, group_name: '第一组' }, { id: 30, name: 'New group key', group_id: 3, group_name: '第三组' }];
const writes = [], errors = [], logRequests = [];
const CONFLICT = others => `旧的「关闭」思考强度现按「默认」使用，与同分组配置 ${others.map(value => `#${value}`).join('、')} 的模型、Key、接口格式和档位重复；请为其中一个配置选择不同思考强度后再生成`;
const ROUND_CONFLICT = config => `同题对比中的配置 #${config} 因旧的「关闭」思考强度按「默认」使用而与同分组配置重复；请调整参测配置，或为其选择不同思考强度后再生成`;
const DUPLICATE = '该分组已有相同模型、Key、接口格式和思考力度的配置';
// Mirror helper/gallery.py: the converted level, the sibling it equals, and duplicates compared after conversion.
const effortOf = group => group.reasoning_effort === 'none' ? 'default' : (group.reasoning_effort ?? 'default');
const sameSetup = (a, b) => a !== b && a.group_id === b.group_id && ['model', 'key_id', 'api_format'].every(key => a[key] === b[key]) && effortOf(a) === effortOf(b);
const conflictsOf = group => group.reasoning_effort === 'none' ? [...configs.values()].filter(other => sameSetup(other, group)).map(other => other.config_id) : [];
const servedGroup = group => ({ ...group, reasoning_effort: effortOf(group), conflicts: conflictsOf(group), next_at: conflictsOf(group).length ? null : group.next_at ?? null });
// Like the real API: a saved member that still needs a test is named, and such a round shows no next run.
const untestedOf = configIDs => configIDs.filter(configID => configs.get(configID)?.test_required === true);
// Like the real API: the saved switch stays, but a round that will be refused names the blocked
// participants and shows no next run.
const servedComparison = () => {
  if (!comparisonConfig) return null;
  const conflicts = comparisonConfig.config_ids.filter(configID => conflictsOf(configs.get(configID)).length), untested = untestedOf(comparisonConfig.config_ids);
  return { ...comparisonConfig, conflicts, untested, next_at: conflicts.length || untested.length ? null : comparisonConfig.next_at };
};
const failedLog = { id: 4, config_id: 2, group_id: 2, round_id: null, config_name: '保留配置', model: 'kept-model', api_format: 'responses', reasoning_effort: 'high',
  created_at: '2026-11-19T05:00:00Z', finished_at: '2026-11-19T05:00:01Z', latency_ms: 1000, status: 'failed', error: '模型服务暂不可用', diagnostic: 'http=503',
  summary: { status: 503, type: 'server_error', code: 'busy', message: '服务繁忙，请稍后再试。', request_id: 'req-log-4', retry_after: 10, elapsed_ms: 980 } };
const otherLog = { ...failedLog, config_id: 1, group_id: 1, config_name: '第一组', model: 'old-model', api_format: 'chat', reasoning_effort: 'default', summary: null, diagnostic: null, error: null };
// If a log response lacks a name or interface, the panel must not guess them.
const legacyLog = { ...otherLog, id: 0, config_name: null, api_format: null, status: 'failed', error: '生成失败，请检查模型、Key 权限或服务连接', diagnostic: 'lookup status=403' };
const logItems = [failedLog, { ...otherLog, id: 3, status: 'success' }, { ...otherLog, id: 2, error: '生成已中断，结果未确认，本次请求不会自动重试' },
  { ...otherLog, id: 1, status: 'running', finished_at: null, latency_ms: null }, legacyLog];
configs.get(2).last_error = failedLog.error;
let failLogs = false, failEarlier = false;
let nextConfigID = 51, rejectDelete = false, holdRun = null, rejectPause = false;
let failCatalog = false, failOptions = false, keyError = null, runReads = 0, rejectSave = false;
let comparisonConfig = null, comparisonRound = null, comparisonReads = 0, rejectComparison = false;
let roundSequence = 100, autoFinishRound = true, holdStop = null;
// What the gateway lists for one Key: the model, the levels stated for it, their source and default.
const modelLists = new Map([
  ['1:10', [{ name: 'legacy-model', efforts: ['low', 'high'], default: 'high', source: 'gateway' }, { name: 'gpt-sample', efforts: null, default: null, source: null }]],
  ['1:11', [{ name: 'only-on-key-11', efforts: ['minimal', 'low', 'medium', 'high'], default: 'medium', source: 'catalog' }]],
  ['3:30', [{ name: 'new-group-model', efforts: ['low', 'medium', 'high'], default: 'high', source: 'gateway' }]],
]);
let failModels = null; const modelRequests = [];
// A test in flight holds the single generation slot; its result is read back by an opaque token.
let testRun = null, remoteTesting = false, testHolds = 1, testOutcome = 'pass', failTestReads = 0, rejectTest = null;
// Like the real API: the budget is null or an integer 1..393216. Anything else is refused before
// anything is stored or started.
const budgetRejected = body => 'max_output_tokens' in body && body.max_output_tokens !== null
  && (typeof body.max_output_tokens !== 'number' || !Number.isInteger(body.max_output_tokens) || body.max_output_tokens < 1 || body.max_output_tokens > 393216);
const BUDGET_ERROR = { detail: [{ loc: ['body', 'max_output_tokens'], msg: 'Input should be a valid integer', type: 'int_type' }] };
let rejectedBudgets = 0;
// Like the real API: a pass is recorded for the setup exactly as tested, and a saved setup whose
// call differs from the tested one is asked for a test again. The older checks below set that flag
// by hand, so this rule is switched on only where it is what is being checked.
const passed = new Set(); let requireTestOnChange = false;
// The budget belongs to the setup a pass covers, as the timeout does.
const setupOf = value => ['group_id', 'model', 'key_id', 'api_format', 'reasoning_effort'].map(key => String(value[key])).join('|') + `|${value.timeout_seconds ?? ''}|${value.max_output_tokens ?? ''}`;
const member = configID => comparisonConfig?.config_ids.includes(configID) || false;
const TEST_PROMPT = '请生成一个精美、有创意、可交互的独立 HTML 或 SVG 作品。只输出完整代码，不使用外部资源。';
const feedWork = () => { const config = configs.get(1); return config && { id: 100, config_id: 1, group_id: config.group_id, round_id: null, title: '最近作品', model: config.model, reasoning_effort: effortOf(config),
  created_at: '2026-11-19T05:00:00Z', finished_at: '2026-11-19T05:00:01Z', latency_ms: 1200, status: 'success', kind: 'html', mime: 'text/html' }; };
const FEED_PREVIEW = '<h1>作品</h1>';
function detail(configID) { return { group: { ...servedGroup(configs.get(configID)), comparison_member: member(configID) }, stats: { success_24h: 1, failed_24h: 0, total: 1 }, works: configID === 2 ? [failedLog] : [] }; }
// Like the real API: ``none`` is refused before the Key is read, and setups are compared after conversion.
const noneSubmitted = body => body.reasoning_effort === 'none';
const duplicateSubmitted = (body, current) => ['model', 'key_id', 'api_format', 'reasoning_effort'].some(key => key in body)
  && [...configs.values()].some(other => other !== current && other.group_id === (current ?? body).group_id && ['model', 'key_id', 'api_format'].every(key => other[key] === body[key]) && effortOf(other) === body.reasoning_effort);
const fixture = `
Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async text=>{if(window.COPY_FAILS)throw new Error('denied');window.COPIED=text}}});
const execCopy=document.execCommand.bind(document);document.execCommand=command=>command==='copy'&&window.COPY_FAILS?false:execCopy(command);
window.realHelperGallery=window.helperGallery;
window.helperGallery=(container,options)=>{ window.VIEW_OPTIONS=options;window.VIEW_CREATED=true;window.VIEW_CREATES=(window.VIEW_CREATES||0)+1;container.textContent='最近生成的作品';return {ready:Promise.resolve(),refresh(){window.VIEW_REFRESHES=(window.VIEW_REFRESHES||0)+1},focusSource(id){window.VIEW_SOURCE=id},destroy(){window.VIEW_DESTROYED=true}} };
const request=async(path,method='GET',data)=>{const response=await fetch('/_helper/api/admin'+path,{method,headers:{'Content-Type':'application/json'},...(data===undefined?{}:{body:JSON.stringify(data)})});const body=await response.json();if(!response.ok)throw new Error(body.detail);return body};
window.controller=helperGalleryAdmin(document.getElementById('admin'),{request});
`;
(async () => {
  const screenshots = await fs.mkdtemp(path.join(os.tmpdir(), 'helper-gallery-admin-'));
  const capture = async (page, name) => page.screenshot({ path: path.join(screenshots, name), fullPage: true });
  const server = http.createServer(async (req, res) => {
    const url = new URL(req.url, 'http://localhost');
    if (url.pathname.startsWith('/_helper/api/')) {
      let raw = ''; for await (const part of req) raw += part;
      const body = raw ? JSON.parse(raw) : undefined;
      const match = url.pathname.match(/^\/_helper\/api\/admin\/gallery\/configs\/(\d+)(\/run|\/pause)?$/);
      let output, status = 200, modelMatch, testMatch;
      if (url.pathname === '/_helper/api/admin/gallery') {
        if (failCatalog) { status = 503; output = { detail: '已保存分组目录暂不可用，请稍后刷新。' }; }
        else output = { groups: [...configs.values()].map(group => ({ ...servedGroup(group), comparison_member: member(group.config_id) })), timezone: 'Asia/Shanghai', default_timeout_seconds: 300, testing: !!testRun || remoteTesting };
      } else if (url.pathname === '/_helper/api/admin/gallery/logs') {
        const query = Object.fromEntries(url.searchParams); logRequests.push(query);
        if (failLogs || (failEarlier && query.before_id)) { status = 503; output = { detail: '记录暂时不可用。' }; }
        else {
          const matching = logItems.filter(row => (query.failures === 'false' || row.status === 'failed') && (!query.before_id || row.id < Number(query.before_id)) && (!query.config_id || row.config_id === Number(query.config_id)));
          const items = matching.slice(0, Number(query.limit || 50));
          output = { items, next_before_id: matching.length > items.length ? items.at(-1).id : null, timezone: 'Asia/Shanghai' };
        }
      } else if (url.pathname === '/_helper/api/admin/gallery/options') {
        if (failOptions) { status = 503; output = { detail: '分组与 Key 目录暂不可用。' }; }
        else output = { groups: upstreamGroups, keys: keyError ? [] : keys, group_error: null, key_error: keyError };
      } else if (req.method === 'POST' && /^\/_helper\/api\/admin\/gallery\/comparison\/rounds\/\d+\/stop$/.test(url.pathname)) {
        writes.push({ path: url.pathname, method: req.method, body });
        if (holdStop) await holdStop;
        if (!comparisonRound || !url.pathname.endsWith(`/rounds/${comparisonRound.id}/stop`)) {
          status = 409; output = { detail: '该轮次已不存在，请刷新后查看当前轮次' };
        } else {
          if (comparisonRound.status === 'running') {
            comparisonRound.status = 'interrupted'; comparisonConfig.running = false;
            for (const item of comparisonRound.items) if (['queued', 'running'].includes(item.status)) {
              item.status = 'interrupted'; configs.get(item.config_id).running = false;
            }
          }
          output = { config: servedComparison(), round: comparisonRound };
        }
      } else if (/^\/_helper\/api\/admin\/gallery\/comparison(?:\/(?:run|pause))?$/.test(url.pathname)) {
        if (req.method !== 'GET') writes.push({ path: url.pathname, method: req.method, body });
        // Like the real API: a timer or a round holding a blocked legacy config is refused before any work.
        const blockedMembers = (req.method === 'PUT' ? body.config_ids : comparisonConfig?.config_ids || []).filter(configID => conflictsOf(configs.get(configID)).length > 0);
        const untestedMembers = (req.method === 'PUT' ? body.config_ids : comparisonConfig?.config_ids || []).filter(configID => !member(configID) && configs.get(configID)?.test_required === true);
        if (req.method === 'DELETE') comparisonConfig = null;
        else if (req.method === 'PUT' && untestedMembers.length) { status = 409; output = { detail: `配置 #${untestedMembers[0]} 尚未通过测试生成，不能新加入同题对比` }; }
        else if (req.method === 'PUT' && body.enabled && blockedMembers.length) { status = 409; output = { detail: ROUND_CONFLICT(blockedMembers[0]) }; }
        else if (req.method === 'PUT') {
          if (rejectComparison) { status = 422; output = { detail: '同题设置暂时无法保存，请重试。' }; }
          else comparisonConfig = { ...body, next_at: body.enabled ? '2026-11-19T00:00:00Z' : null, running: false };
        } else if (url.pathname.endsWith('/pause')) comparisonConfig.enabled = false;
        else if (url.pathname.endsWith('/run') && blockedMembers.length) { status = 409; output = { detail: ROUND_CONFLICT(blockedMembers[0]) }; }
        else if (url.pathname.endsWith('/run')) {
          comparisonConfig.running = true; comparisonReads = 0;
          comparisonRound = { id: ++roundSequence, prompt: comparisonConfig.prompt, status: 'running', items: comparisonConfig.config_ids.map((configID, index) => ({ config_id: configID, group_id: configs.get(configID).group_id, name: configs.get(configID).name, model: configs.get(configID).model, status: index ? 'queued' : 'running' })) };
        } else if (autoFinishRound && comparisonRound?.status === 'running' && ++comparisonReads > 1) {
          comparisonRound.status = 'partial'; comparisonConfig.running = false;
          comparisonRound.items.forEach((item, index) => { item.status = index ? 'failed' : 'success'; });
        }
        output ??= { config: servedComparison(), round: comparisonRound, timezone: 'Asia/Shanghai' };
      } else if (url.pathname === '/_helper/api/admin/gallery/configs' && req.method === 'POST') {
        writes.push({ path: url.pathname, method: req.method, body });
        // A new setup leaves the budget to the gateway unless one is sent.
        if (budgetRejected(body)) { rejectedBudgets++; status = 422; output = BUDGET_ERROR; }
        else if (noneSubmitted(body)) { status = 422; output = { detail: [{ loc: ['body', 'reasoning_effort'], msg: 'Input should be one of the documented levels', type: 'literal_error' }] }; }
        else if (rejectSave) { status = 409; output = { detail: '所选 Key 已失效，请刷新后重试。' }; }
        else if (duplicateSubmitted(body, null)) { status = 409; output = { detail: DUPLICATE }; }
        else {
          const configID = nextConfigID++;
          configs.set(configID, { max_output_tokens: null, ...body, config_id: configID, running: false }); output = detail(configID);
        }
      } else if (match) {
        const configID = Number(match[1]);
        if (req.method !== 'GET') writes.push({ path: url.pathname, method: req.method, body });
        if (!configs.has(configID)) { status = 404; output = { detail: '配置不存在' }; }
        else if (req.method === 'DELETE') {
          if (rejectDelete) { status = 409; output = { detail: '正在生成，不能删除此配置。' }; }
          else {
            configs.delete(configID);
            if (comparisonRound) comparisonRound.items = comparisonRound.items.filter(item => item.config_id !== configID);
            output = { deleted: true };
          }
        } else if (req.method === 'PUT' && budgetRejected(body)) { rejectedBudgets++; status = 422; output = BUDGET_ERROR; }
        else if (req.method === 'PUT' && noneSubmitted(body)) { status = 422; output = { detail: [{ loc: ['body', 'reasoning_effort'], msg: 'Input should be one of the documented levels', type: 'literal_error' }] }; }
        else if (req.method === 'PUT') {
          if (rejectSave) { status = 422; output = { detail: '所选 Key 已失效，请刷新后重试。' }; }
          else if (duplicateSubmitted(body, configs.get(configID))) { status = 409; output = { detail: DUPLICATE }; }
          else {
            // Like the real API: an omitted budget keeps the stored one; an explicit null clears it.
            const previous = configs.get(configID), next = { ...previous, ...body, config_id: configID };
            if (requireTestOnChange) next.test_required = (previous.test_required === true || setupOf(next) !== setupOf(previous)) && !passed.has(setupOf(next));
            configs.set(configID, next); output = detail(configID);
          }
        } else if (match[2] === '/pause') { if (rejectPause) { status = 503; output = { detail: '暂停失败，请稍后重试。' }; } else { configs.get(configID).enabled = false; output = detail(configID); } }
        else if (match[2] === '/run' && conflictsOf(configs.get(configID)).length) { status = 409; output = { detail: CONFLICT(conflictsOf(configs.get(configID))) }; }
        else if (match[2] === '/run') { if (holdRun) await holdRun; configs.get(configID).running = true; runReads = 0; output = { status: 'queued' }; }
        else {
          const group = configs.get(configID);
          if (!group) { status = 404; output = { detail: '分组未配置' }; }
          else { if (group.running && ++runReads > 1) group.running = false; output = detail(configID); }
        }
      } else if ((modelMatch = url.pathname.match(/^\/_helper\/api\/admin\/gallery\/groups\/(\d+)\/models$/))) {
        const listKey = `${modelMatch[1]}:${url.searchParams.get('key_id')}`; modelRequests.push(listKey);
        if (failModels === listKey) { status = 503; output = { detail: '模型清单暂不可用。' }; }
        else output = { models: modelLists.get(listKey) || [] };
      } else if (url.pathname === '/_helper/api/admin/gallery/test' && req.method === 'POST') {
        writes.push({ path: url.pathname, method: req.method, body });
        if (budgetRejected(body)) { rejectedBudgets++; status = 422; output = BUDGET_ERROR; }
        else if (rejectTest) { status = 409; output = { detail: rejectTest }; }
        else { testRun = { id: randomBytes(16).toString('hex'), reads: 0, body }; output = { id: testRun.id, status: 'running' }; }
      } else if (url.pathname === '/_helper/api/admin/gallery/feed') {
        const work = feedWork(), config = configs.get(1);
        const items = work ? [{ config_id: 1, group_id: config.group_id, name: config.name, model: config.model, reasoning_effort: effortOf(config), status: 'success', created_at: work.created_at, round_id: null, group_name: '第一组', platform: 'openai', history: [],
          work: url.searchParams.get('view') === 'summary' ? { ...work, has_preview: true } : { ...work, preview: FEED_PREVIEW } }] : [];
        const revision = createHash('sha256').update(JSON.stringify([items, null])).digest('hex');
        output = url.searchParams.get('view') === 'summary'
          ? (url.searchParams.get('revision') === revision ? { unchanged: true, revision } : { items, next_at: null, timezone: 'Asia/Shanghai', revision })
          : { items, next_at: null, timezone: 'Asia/Shanghai' };
      } else if (url.pathname === '/_helper/api/admin/gallery/previews' && req.method === 'POST') {
        const works = Array.isArray(body?.works) ? body.works : [];
        output = works.length && works.every(entry => Number.isSafeInteger(entry?.config_id) && entry.config_id > 0 && Number.isSafeInteger(entry?.work_id) && entry.work_id > 0)
          ? { items: works.filter(entry => entry.config_id === 1 && entry.work_id === 100 && configs.has(1)).map(entry => ({ config_id: entry.config_id, group_id: configs.get(1).group_id, id: entry.work_id, kind: 'html', mime: 'text/html', preview: FEED_PREVIEW })),
              deferred: works.filter(entry => !(entry.config_id === 1 && entry.work_id === 100 && configs.has(1))).map(entry => ({ config_id: entry.config_id, work_id: entry.work_id })) }
          : { items: [], deferred: [] };
      } else if (url.pathname === '/_helper/api/admin/gallery/configs/1/works/100') {
        output = feedWork() && { ...feedWork(), content: FEED_PREVIEW, prompt: '最近一轮的提示词' };
      } else if ((testMatch = url.pathname.match(/^\/_helper\/api\/admin\/gallery\/test\/([a-f0-9]{32})$/)) && req.method === 'GET') {
        if (!testRun || testRun.id !== testMatch[1]) { status = 404; output = { detail: '测试结果已失效或不存在' }; }
        else if (failTestReads > 0) { failTestReads--; status = 503; output = { detail: '状态暂不可用' }; }
        else if (++testRun.reads <= testHolds) output = { id: testRun.id, status: 'running' };
        else {
          const body = testRun.body, base = { id: testRun.id, prompt: comparisonConfig?.prompt || TEST_PROMPT, model: body.model, reasoning_effort: body.reasoning_effort };
          // Only a displayable HTML or image reply is a pass, recorded for the setup that was tested.
          if (testOutcome === 'fail') output = { ...base, status: 'failed', kind: null, content: null, latency_ms: 900, error: '模型服务暂不可用', diagnostic: 'http=503',
            summary: { status: 503, type: 'server_error', code: 'busy', message: '服务繁忙，请稍后再试。', request_id: 'req-test-1' }, effort_hint: { levels: ['low', 'high', 'max'], key_id: body.key_id, api_format: body.api_format } };
          else {
            if (testOutcome === 'pass') { passed.add(setupOf(body)); for (const config of configs.values()) if (setupOf(config) === setupOf(body)) delete config.test_required; }
            output = { ...base, status: 'success', kind: testOutcome === 'text' ? 'text' : 'html', qualified: testOutcome !== 'text', latency_ms: 1500,
              content: testOutcome === 'text' ? 'plain text' : '<main><h1>测试作品</h1><script>parent.PWNED=1</script></main>' };
          }
          testRun = null;
        }
      } else { status = 404; output = { detail: 'Not found' }; }
      res.writeHead(status, { 'Content-Type': 'application/json' }); res.end(JSON.stringify(output)); return;
    }
    if (url.pathname === '/fixture.js') { res.writeHead(200, { 'Content-Type': 'text/javascript' }); res.end(fixture); return; }
    if (url.pathname.startsWith('/_helper/static/')) {
      const file = path.join(root, 'helper/static', path.basename(url.pathname));
      res.writeHead(200, { 'Content-Type': file.endsWith('.js') ? 'text/javascript' : 'text/css' }); res.end(await fs.readFile(file)); return;
    }
    res.writeHead(200, { 'Content-Type': 'text/html', 'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; object-src 'none'" });
    res.end('<!doctype html><html><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="icon" href="data:,"><link rel="stylesheet" href="/_helper/static/style.css"><link rel="stylesheet" href="/_helper/static/gallery-view.css"><link rel="stylesheet" href="/_helper/static/gallery-admin.css"><script src="/_helper/static/icons.js" defer></script><script src="/_helper/static/gallery-view.js" defer></script><script src="/_helper/static/gallery-admin.js" defer></script><script src="/_helper/static/subscription-platform.js" defer></script><script src="/fixture.js" defer></script></head><body class="embedded"><main id="admin" class="embed-shell"></main></body></html>');
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const browser = await chromium.launch({ executablePath: process.env.HELPER_CHROMIUM_PATH || '/usr/bin/chromium', headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1100 }, locale: 'zh-CN' });
    page.on('pageerror', error => errors.push(error.message)); let acceptDialog = true, lastDialog = '';
    page.on('dialog', dialog => { lastDialog = dialog.message(); return acceptDialog ? dialog.accept() : dialog.dismiss(); });
    const card = groupID => page.locator(`[data-gallery-group-id="${groupID}"]`);
    const row = configID => page.locator(`[data-gallery-config-id="${configID}"]`);
    const section = key => page.locator(`#gallery-${key}`);
    const inViewport = locator => locator.evaluate(node => {
      const rect = node.getBoundingClientRect();
      return rect.bottom > 0 && rect.top < window.innerHeight && rect.width > 0 && rect.height > 0;
    });
    const gotoSection = async key => {
      await section(key).evaluate(node => node.scrollIntoView({ block: 'start', behavior: 'instant' }));
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    };
    const more = async value => { await row(value).getByRole('button', { name: '更多' }).click(); await row(value).locator('.helper-gallery-more').waitFor(); };
    const edit = async configID => {
      if (await page.locator('dialog.helper-gallery-admin-editor[open]').count()) await close();
      await gotoSection('configs'); await row(configID).getByRole('button', { name: /^编辑配置 / }).click();
      await page.getByRole('dialog', { name: /^编辑配置 / }).waitFor(); await page.locator('[name=gallery_model]').waitFor();
    };
    const refresh = () => page.evaluate(() => window.controller.refresh());
    const retry = () => page.getByRole('button', { name: '重新读取配置', exact: true }).click();
    const close = async () => page.getByRole('button', { name: '关闭编辑', exact: true }).click();
    const budgetControl = page.locator('[name=gallery_max_output_tokens]');
    await page.goto(`http://127.0.0.1:${server.address().port}/_helper/setup`);
    await row(1).waitFor(); assert.equal(await page.locator('[data-gallery-group-id]').count(), 2);
    assert.equal(await page.locator('[name=gallery_model]').count(), 0, 'persisted records do not auto-open a form');
    assert.equal(await page.evaluate(() => window.VIEW_CREATED), undefined, 'work grid stays collapsed until requested');
    assert.match(await row(1).innerText(), /old-model/); assert.match(await row(1).innerText(), /Primary team key/); assert.match(await row(1).innerText(), /不传参数/);
    assert.match(await row(2).innerText(), /high/); assert.equal(await page.evaluate(() => window.PWNED), undefined); assert.equal(await page.locator('#admin img').count(), 0);
    // The platform is selected by group ID, never by the display name, model or Key alias.
    const badge = row(1).locator('[data-platform]');
    assert.equal(await badge.count(), 1);
    assert.equal(await badge.textContent(), 'Zhipu GLM');
    assert.equal(await badge.getAttribute('class'), 'inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-medium bg-indigo-100 text-indigo-700 dark:bg-indigo-900/30 dark:text-indigo-400');
    const logo = badge.locator('svg');
    assert.deepEqual(await logo.evaluate(svg => [svg.namespaceURI, svg.getAttribute('viewBox'), svg.getAttribute('fill'), svg.getAttribute('aria-hidden'), svg.firstElementChild.getAttribute('fill-rule')]),
      ['http://www.w3.org/2000/svg', '0 0 24 24', 'currentColor', 'true', 'evenodd']);
    assert.equal(createHash('sha256').update(await logo.locator('path').getAttribute('d')).digest('hex'),
      '565b851640f14d4b2baa88d47ad1d87cd7bfbb10dcc3d560699e5e67b15cb60b', 'v0.2.33 PlatformIcon.vue Zhipu path');
    assert.deepEqual(await badge.evaluate(node => {
      const css = getComputedStyle(node), rect = node.querySelector('svg').getBoundingClientRect();
      return [css.display.endsWith('flex'), css.alignItems, css.columnGap, css.fontSize, css.padding, rect.width, rect.height];
    }), [true, 'center', '6px', '12px', '2px 10px', 12, 12]);
    const badgeColors = () => badge.evaluate(node => [getComputedStyle(node).backgroundColor, getComputedStyle(node).color]);
    assert.deepEqual(await badgeColors(), ['rgb(224, 231, 255)', 'rgb(67, 56, 202)'], 'compiled indigo-100/700 colors');
    assert.equal(await row(1).locator('.helper-gallery-group .name').textContent(), '官方分组 1');
    assert.equal(await row(1).locator('.helper-gallery-model bdi').textContent(), malicious);
    assert.equal(await row(2).locator('[data-platform]').count(), 0, 'a missing platform leaves the group and Key fallback intact');
    assert.match(await row(2).innerText(), /官方分组 2[\s\S]*Key #20/);
    assert.deepEqual(await page.evaluate(() => {
      const ledger = helperSubscriptionPlatform('composite', '未收录'), missing = helperSubscriptionPlatform('zhipu', '');
      const unknown = helperPlatformBadge('devin'); // ledger-only: generic upstream globe, not the subscription mark
      return [helperPlatformBadge('  '), helperPlatformBadge('composite').querySelectorAll('circle').length,
        unknown.textContent, unknown.querySelector('path').getAttribute('d') === helperPlatformBadge('typesafe').querySelector('path').getAttribute('d'),
        ledger.querySelectorAll('svg').length, missing.textContent, missing.querySelectorAll('svg').length];
    }), [null, 3, 'devin', true, 0, '平台未记录', 0]);
    await capture(page, 'saved-groups.png');
    // A single set of controls follows config IDs across pages, filters and stacked sections. No selection
    // changes the saved roster, posts a job or resolves a model list just to populate the table.
    assert.equal(await page.locator('.helper-subnav, [data-gallery-tab]').count(), 0, 'no internal secondary tabs remain');
    assert.equal(await page.locator('.page-head').count(), 0, 'no console page-head added');
    assert.deepEqual(await page.locator('#admin > section .card-header h2').allTextContents(), ['测评配置', '同题对比', '作品预览', '生成日志']);
    const sectionBoxes = await page.locator('.helper-gallery-admin-catalog .card, #gallery-comparison, #gallery-preview, #gallery-logs').evaluateAll(nodes => nodes.map(node => {
      const r = node.getBoundingClientRect();
      return { x: Math.round(r.x), y: Math.round(r.y), width: Math.round(r.width), height: Math.round(r.height) };
    }));
    assert.equal(sectionBoxes.length, 4);
    assert.equal(sectionBoxes.every((box, i) => box.width > 0 && box.height > 0 && box.x === sectionBoxes[0].x && box.width === sectionBoxes[0].width && (i === 0 || box.y > sectionBoxes[i - 1].y)), true, 'all four cards are visible in order and share one width');
    assert.equal(await page.evaluate(() => window.VIEW_CREATED), undefined, 'offscreen preview stays idle until scrolled or opened');
    assert.equal(logRequests.length, 0, 'offscreen logs stay idle until scrolled');
    assert.deepEqual((await page.locator('.helper-gallery-table th').allTextContents()).slice(1), ['模型 / 展示名', '分组 / 平台', '接口 / Key 名', '思考档位', '测试状态', '调度', '操作']);
    assert.equal(await page.locator('.helper-gallery-table thead th').first().evaluate(cell => getComputedStyle(cell).position), 'sticky');
    const selected = value => row(value).locator('[data-gallery-select]');
    const bulk = page.locator('.helper-gallery-bulk');
    const search = page.getByRole('searchbox', { name: '搜索模型或展示名' });
    const chooseFilter = (name, value) => page.getByRole('combobox', { name, exact: true }).selectOption(value);
    const rowCount = () => page.locator('tr[data-gallery-config-id]').count();
    const savedName = configs.get(1).name, savedKeyName = keys[0].name;
    configs.get(1).name = keys[0].name = 'gpt';
    for (let index = 0; index < 24; index++) {
      configs.set(100 + index, { ...configs.get(1), config_id: 100 + index, group_id: 3, name: `第三组示例 ${index}`, model: `sample-${index}`, key_id: 30, test_required: index === 3 });
    }
    await refresh();
    assert.equal(await rowCount(), 10); assert.equal(await page.getByRole('button', { name: '新增配置' }).isDisabled(), true, '32 saved configs is the server limit');
    assert.equal(await badge.textContent(), 'Zhipu GLM');
    assert.equal(await row(100).locator('[data-platform]').textContent(), 'OpenAI');
    const identities = row(1).locator('.helper-gallery-identity');
    assert.deepEqual(await identities.evaluateAll(nodes => nodes.map(node => [node.title, node.querySelector('bdi').innerText,
      node.querySelector('svg').getBoundingClientRect().width, getComputedStyle(node).fontSize])),
      [['展示名：gpt', 'gpt', 12, '12px'], ['Key 名：gpt', 'gpt', 12, '12px']]);
    assert.equal(await row(1).locator(':is(.helper-gallery-model, .helper-gallery-key) > .secondary').count(), 0);
    assert.equal(await page.evaluate(() => window.controller.canLeave()), true);
    assert.equal(await selected(2).isDisabled(), true); assert.equal(await row(63).locator('[data-schedule]').isDisabled(), true);
    await selected(1).check(); await capture(page, 'config-table-draft.png');
    await page.getByRole('button', { name: '下一页' }).click();
    await selected(105).check(); assert.equal(await selected(103).isDisabled(), true);
    await chooseFilter('筛选分组', '3'); await chooseFilter('测试状态', 'needed');
    assert.equal(await rowCount(), 1); assert.equal(await selected(103).isDisabled(), true); assert.equal(await row(103).locator('[data-schedule]').isDisabled(), true);
    await chooseFilter('测试状态', ''); await search.fill('第三组示例 5');
    assert.equal(await rowCount(), 1); assert.equal(await selected(105).isChecked(), true);
    await search.fill('SAMPLE-5'); assert.equal(await selected(105).isChecked(), true, 'search matches model and display name');
    await chooseFilter('筛选接口', 'responses'); await page.getByText('没有符合条件的配置', { exact: false }).first().waitFor();
    await page.getByRole('button', { name: '清除筛选' }).click(); await chooseFilter('调度方式', 'on');
    assert.equal(await rowCount(), 3); await chooseFilter('调度方式', '');
    await chooseFilter('每页条数', '50'); assert.equal(await rowCount(), 32);
    assert.equal(await selected(1).isChecked(), true); assert.equal(await selected(105).isChecked(), true);
    await chooseFilter('每页条数', '10'); assert.match(await bulk.innerText(), /已选 2 项 · 已保存 0 项.*待加入 #1、#105/);
    await bulk.getByRole('button', { name: '设置同题对比' }).click();
    assert.equal(await inViewport(section('comparison')), true, 'bulk comparison action scrolls to comparison section');
    assert.equal(await page.locator('[name=gallery_comparison_config_ids]:checked').count(), 2);
    const comparisonStatus = page.locator('.helper-gallery-comparison-form > .helper-gallery-admin-status');
    assert.equal(await comparisonStatus.locator('.pill').innerText(), '同题定时已暂停');
    assert.equal(await comparisonStatus.evaluate(node => {
      const pill = node.querySelector('.pill').getBoundingClientRect(), caption = node.querySelector('.caption');
      const text = caption.getBoundingClientRect();
      return getComputedStyle(caption).fontSize === '12px' && text.left >= pill.right && Math.abs(text.top + text.height / 2 - pill.top - pill.height / 2) < 1;
    }), true, 'paused status and its caption share a center line on desktop');
    await page.setViewportSize({ width: 320, height: 710 });
    assert.equal(await comparisonStatus.evaluate(node => {
      const pill = node.querySelector('.pill').getBoundingClientRect(), text = node.querySelector('.caption').getBoundingClientRect();
      return text.top >= pill.bottom && text.right <= node.getBoundingClientRect().right && node.scrollWidth <= node.clientWidth;
    }), true, 'the caption wraps below the pill without overflow on mobile');
    await page.setViewportSize({ width: 1440, height: 1100 });
    await page.locator('[name=gallery_comparison_config_ids][value="105"]').uncheck();
    assert.equal(await page.getByRole('button', { name: '保存同题设置' }).isDisabled(), true, 'a one-member draft cannot be published');
    await section('comparison').getByRole('button', { name: '选择配置', exact: true }).click();
    assert.equal(await inViewport(section('configs')), true, 'choose-configs button scrolls back to the config table');
    acceptDialog = false;
    assert.equal(await page.evaluate(() => window.controller.canLeave()), false); assert.match(lastDialog, /同题对比有未保存/);
    assert.equal(await selected(1).isChecked(), true, 'cancelling navigation leaves the draft intact');
    await row(1).locator('[data-schedule]').click(); assert.match(lastDialog, /消耗分组 Key/); assert.equal(await row(1).locator('[data-schedule]').isChecked(), false);
    await page.getByRole('checkbox', { name: '选择本页可选配置' }).check();
    assert.equal(await page.locator('[data-gallery-select]:checked').count(), 9, 'page selection skips the revoked Key');
    await bulk.getByRole('button', { name: '清空选择' }).click();
    assert.equal(await page.evaluate(() => window.controller.canLeave()), true);
    assert.equal(comparisonConfig, null); assert.equal(writes.length, 0); assert.equal(modelRequests.length, 0);
    assert.equal(new URL(page.url()).hash, '', 'gallery subnavigation does not change the external route');
    acceptDialog = true;
    for (let index = 0; index < 24; index++) configs.delete(100 + index);
    configs.get(1).name = savedName; keys[0].name = savedKeyName; await refresh();
    // Row enable must not overwrite another administrator's settings with the earlier table snapshot.
    configs.get(1).max_output_tokens = 2048;
    await row(1).locator('[data-schedule]').click();
    await page.getByText('配置已变更，未开启定时。请核对最新设置后重试。', { exact: true }).waitFor();
    assert.equal(writes.length, 0); assert.equal(configs.get(1).enabled, false);
    assert.equal(configs.get(1).max_output_tokens, 2048); assert.equal(await row(1).locator('[data-schedule]').isChecked(), false);
    configs.get(1).max_output_tokens = 8192; await refresh();
    rejectSave = true;
    await row(1).locator('[data-schedule]').click(); await page.getByText('所选 Key 已失效，请刷新后重试。', { exact: true }).waitFor();
    assert.equal(await row(1).locator('[data-schedule]').isChecked(), false, 'a rejected inline toggle returns to its saved value');
    assert.equal(writes.at(-1).body.max_output_tokens, 8192); assert.equal(writes.at(-1).body.enabled, true);
    assert.equal(configs.get(1).enabled, false); rejectSave = false;
    assert.equal(writes.length, 1, 'the failed inline toggle was not retried');
    writes.pop(); // isolate this refused PUT from the subsequent first successful editor PUT
    await refresh();
    // ``none`` is retired: never offered, never submitted. A stored legacy ``none`` is shown and used as
    // the default. One whose converted setup equals a sibling's is kept with its history but never run.
    const effortOptions = () => page.locator('[name=gallery_reasoning_effort] option').evaluateAll(nodes => nodes.map(node => [node.value, node.textContent]));
    const runButton = configID => row(configID).locator('[data-run-config]');
    const formRun = () => page.locator('.helper-gallery-admin-form').getByRole('button', { name: '生成一轮', exact: true });
    assert.match(await row(61).innerText(), /不传参数/); assert.doesNotMatch(await row(61).innerText(), /无/); assert.match(await row(61).innerText(), /档位重复/);
    assert.equal(await runButton(61).isDisabled(), true, 'a converted legacy setup equal to a sibling is never run');
    assert.match(await runButton(61).getAttribute('title'), /与配置 #62 重复/);
    assert.doesNotMatch(await row(62).innerText(), /档位重复/); assert.equal(await runButton(62).isDisabled(), false, 'the sibling it equals still runs');
    assert.doesNotMatch(await row(63).innerText(), /无/);
    await edit(61); await page.locator('[name=gallery_model] option[value="legacy-model"]').waitFor({ state: 'attached' });
    assert.deepEqual(await effortOptions(), [['default', '不传参数'], ['minimal', 'minimal'], ['low', 'low（网关列出）'], ['medium', 'medium'], ['high', 'high（网关列出）'], ['xhigh', 'xhigh'], ['max', 'max']], 'levels are the raw values, the ones the model lists are marked, the retired one is not offered');
    assert.equal(await page.locator('[name=gallery_reasoning_effort]').inputValue(), 'default', 'a stored legacy ``none`` is offered as the default it runs as');
    await page.getByText('旧的「关闭」思考强度现按「默认」使用，与配置 #62 的模型、Key、接口格式和档位重复。此配置不会自动或手动生成，也不会参与同题轮次；请选择不同思考强度后保存。', { exact: true }).waitFor();
    assert.equal(await formRun().isDisabled(), true); assert.equal(await page.locator('[name=gallery_enabled]').isEnabled(), true, 'a running timer can still be switched off');
    await capture(page, 'legacy-none-conflict.png');
    // Saving the converted level again is an ordinary duplicate; the server message is shown as is.
    await page.getByRole('button', { name: '保存配置', exact: true }).click();
    await page.getByText('该分组已有相同模型、Key、接口格式和思考力度的配置', { exact: true }).waitFor();
    assert.equal(configs.get(61).reasoning_effort, 'none', 'a refused save leaves the stored setup untouched');
    assert.deepEqual(writes.at(-1).body, { name: '旧关闭档位', model: 'legacy-model', key_id: 10, api_format: 'chat', reasoning_effort: 'default', interval_minutes: 30, timeout_seconds: null, max_output_tokens: 8192, enabled: true });
    // Choosing another level restores the configuration.
    await page.locator('[name=gallery_reasoning_effort]').selectOption('low'); await page.getByRole('button', { name: '保存配置', exact: true }).click(); await page.getByText('配置已保存。', { exact: true }).waitFor();
    assert.equal(configs.get(61).reasoning_effort, 'low'); assert.doesNotMatch(await row(61).innerText(), /档位重复/); assert.match(await row(61).innerText(), /low/);
    assert.equal(await runButton(61).isDisabled(), false);
    await edit(63); assert.equal(await formRun().isDisabled(), true); assert.equal(await page.locator('[name=gallery_enabled]').isDisabled(), true, 'a blocked config cannot switch its timer on'); await close();
    // The list-area success message of this block must not linger for the later save checks: a refresh clears it.
    await refresh();
    const logs = page.locator('.helper-gallery-logs'), failures = logs.getByLabel('仅看失败'), filter = logs.getByLabel('配置', { exact: true });
    const logNav = logs.getByRole('navigation', { name: '生成日志分页' });
    const earlier = logNav.getByRole('button', { name: '下一页' });
    const newer = logNav.getByRole('button', { name: '上一页' });
    const beforeLogScroll = logRequests.length;
    await Promise.all([page.waitForResponse(response => response.url().includes('/gallery/logs?')), gotoSection('logs')]);
    const failedRow = logs.getByRole('row').filter({ hasText: '保留配置' });
    await failedRow.waitFor(); assert.equal(await failures.isChecked(), true);
    assert.equal(logRequests.length, beforeLogScroll + 1);
    await gotoSection('configs'); await gotoSection('logs');
    assert.equal(logRequests.length, beforeLogScroll + 1, 'scrolling back to already-loaded logs does not re-read');
    assert.equal(logRequests.at(-1).failures, 'true');
    assert.equal(await filter.locator('option[value="2"]').textContent(), '#2 · 已撤销 Key 的分组 · kept-model');
    assert.deepEqual(await logs.locator('th').allTextContents(), ['时间', '配置', '耗时', '结果', '类型 / 代码', '摘要', 'Request ID']);
    assert.match(await failedRow.innerText(), /kept-model · high · 当前接口 Responses/);
    assert.equal(await failedRow.locator('.pill.red').innerText(), '生成失败');
    assert.match(await failedRow.innerText(), /HTTP 503/); assert.match(await failedRow.innerText(), /server_error \/ busy/);
    assert.equal(await failedRow.getByText(failedLog.summary.message).getAttribute('title'), failedLog.summary.message);
    assert.equal(await failedRow.locator('code').innerText(), 'req-log-4');
    assert.equal(await logs.locator('.pill.amber').innerText(), '已中断');
    assert.deepEqual(await logs.getByTitle('网关未返回可识别的错误体').allInnerTexts(), ['—', '—']);
    await failedRow.getByRole('button', { name: '复制该条诊断' }).click();
    const copiedFailure = '[2026-11-19T05:00:00Z] 配置「保留配置」#2（分组 2） 模型 kept-model · 思考强度 high · 当前接口 responses · 耗时 1000ms\n结果：失败 · HTTP 503 · type=server_error · code=busy · request_id=req-log-4\n原因：模型服务暂不可用\n摘要：服务繁忙，请稍后再试。\n诊断：http=503';
    assert.equal(await page.evaluate(() => window.COPIED), copiedFailure);
    // When both copy paths are denied, the row itself carries the whole diagnosis for manual selection.
    await page.evaluate(() => { window.COPY_FAILS = true; });
    await failedRow.getByRole('button', { name: '复制该条诊断' }).click(); await logs.getByText('复制失败，请手动选择并复制日志。').waitFor();
    const selectable = await failedRow.innerText();
    for (const part of ['生成失败', 'HTTP 503', 'server_error / busy', 'http=503', failedLog.error, failedLog.summary.message, 'req-log-4']) assert.ok(selectable.includes(part), `row text lacks ${part}`);
    await page.evaluate(() => { window.COPY_FAILS = false; });
    const copyPage = logs.getByRole('button', { name: '复制本页失败' });
    await copyPage.click();
    const blocks = (await page.evaluate(() => window.COPIED)).split('\n\n');
    assert.equal(blocks.length, 3); assert.equal(blocks[0], copiedFailure); assert.match(blocks[1], /结果：已中断\n/);
    assert.match(blocks[2], /配置「未知」#1[\s\S]*当前接口 未知[\s\S]*诊断：lookup status=403$/);
    const successes = Array.from({ length: 16 }, (_, n) => ({ ...otherLog, status: 'success', id: 20 - n }));
    logItems.unshift(...successes);
    await failures.uncheck(); await logNav.getByText('第 1 页').waitFor();
    assert.equal(logRequests.at(-1).limit, '10'); assert.equal(logRequests.at(-1).failures, 'false');
    assert.equal(await logs.locator('tbody tr').count(), 10); assert(await newer.isDisabled()); assert(await copyPage.isDisabled());
    failEarlier = true; await earlier.click(); await logs.getByText('生成日志读取失败：记录暂时不可用。').waitFor();
    assert.equal(await logs.locator('tbody tr').count(), 10); assert.equal(logRequests.at(-1).before_id, '11');
    assert(await earlier.isEnabled());
    failEarlier = false; await earlier.click(); await logNav.getByText('第 2 页').waitFor();
    assert.equal(logRequests.at(-1).before_id, '11'); assert.equal(await logs.locator('tbody tr').count(), 10);
    await earlier.click(); const legacyRow = logs.getByRole('row').filter({ hasText: 'lookup status=403' }); await legacyRow.waitFor();
    assert(await earlier.isDisabled()); assert.equal(await logs.locator('tbody tr').count(), 1);
    assert.match(await legacyRow.innerText(), /未知[\s\S]*old-model · 不传参数 · 当前接口 未知/, 'unknown name and interface are not borrowed from the current configuration');
    await copyPage.click(); assert.equal(await page.evaluate(() => window.COPIED), blocks[2]);
    await newer.click(); await logNav.getByText('第 2 页').waitFor();
    assert.equal(logRequests.at(-1).before_id, '11'); await copyPage.click();
    assert.equal(await page.evaluate(() => window.COPIED), blocks.slice(0, 2).join('\n\n'));
    logItems.splice(0, 16);
    await filter.selectOption('2'); await logs.getByText('本页 1 条 · 失败 1 条').waitFor();
    assert(await logNav.isHidden());
    logItems.unshift(...successes.slice(0, 6));
    await filter.selectOption('1'); await logs.getByText('本页 10 条 · 失败 2 条').waitFor();
    assert(await logNav.isHidden(), 'exactly ten rows is a single page');
    logItems.unshift(successes[6]);
    await filter.selectOption('2'); await failedRow.waitFor(); await filter.selectOption('1');
    await earlier.click(); await logNav.getByText('第 2 页').waitFor();
    assert.equal(await logs.locator('tbody tr').count(), 1); assert(await earlier.isDisabled());
    logItems.splice(0, 7);
    const savedLogs = logItems.splice(0);
    await filter.selectOption(''); await logs.getByText('没有符合条件的生成记录。').waitFor();
    assert(await logNav.isHidden()); assert(await copyPage.isDisabled());
    logItems.push(...savedLogs);
    await filter.selectOption('2'); await failedRow.waitFor();
    assert.equal(logRequests.at(-1).config_id, '2'); assert.equal(logRequests.at(-1).before_id, undefined);
    failLogs = true; await failures.check(); await logs.getByText('生成日志读取失败：记录暂时不可用。').waitFor();
    assert.equal(await logs.locator('table').count(), 0, 'a 503 does not display the previous table');
    failLogs = false; await gotoSection('configs'); await gotoSection('logs'); await failedRow.waitFor();
    await filter.selectOption(''); await failedRow.waitFor();
    // The model is a picker over the Key's real list. A saved name outside that list is kept as an
    // explicit custom value instead of being swapped for a listed one.
    const modelSelect = () => page.locator('[name=gallery_model]'), customModel = () => page.locator('[name=gallery_model_custom]');
    const typeModel = async value => { if (await modelSelect().inputValue() !== '__custom__') await modelSelect().selectOption('__custom__'); await customModel().fill(value); };
    const model = { fill: typeModel, inputValue: () => customModel().inputValue() };
    await edit(1);
    await modelSelect().locator('option[value="legacy-model"]').waitFor({ state: 'attached' });
    assert.equal(await modelSelect().inputValue(), '__custom__'); assert.equal(await customModel().inputValue(), 'old-model');
    assert.deepEqual(await modelSelect().locator('option').evaluateAll(nodes => nodes.map(node => node.value)), ['', 'legacy-model', 'gpt-sample', '__custom__'], 'nothing is selected on the administrator\'s behalf');
    assert.match(await page.locator('.helper-gallery-admin-form .helper-gallery-admin-model-hint').first().innerText(), /old-model 不在该 Key 的清单中，已按原样保留/);
    assert.equal(await page.locator('[name=gallery_reasoning_effort]').inputValue(), 'default');
    assert.equal(await page.locator('[name=gallery_prompt]').count(), 0);
    await page.getByText('生成会实际调用所选模型并消耗该分组 Key 的额度。单独生成使用「同题对比」已保存的统一提示词，未保存过时用默认提示词。', { exact: true }).waitFor();
    await model.fill('new-model'); await page.locator('[name=gallery_api_format]').selectOption('responses'); await page.locator('[name=gallery_reasoning_effort]').selectOption('xhigh');
    const timeoutControl = page.getByLabel('生成超时（秒）', { exact: false });
    assert.equal(await timeoutControl.inputValue(), '', 'old groups inherit server timeout');
    assert.equal(await timeoutControl.getAttribute('placeholder'), '默认 300 秒');
    const writesBeforeTimeout = writes.length;
    await timeoutControl.fill('29'); assert.equal(await timeoutControl.evaluate(node => node.checkValidity()), false);
    await timeoutControl.fill('901'); assert.equal(await timeoutControl.evaluate(node => node.checkValidity()), false);
    await timeoutControl.fill('600.5'); assert.equal(await timeoutControl.evaluate(node => node.checkValidity()), false);
    assert.equal(writes.length, writesBeforeTimeout);
    await timeoutControl.fill('600');
    await capture(page, 'group-timeout-600.png');
    await page.locator('[name=gallery_interval_minutes]').fill('45'); await page.getByRole('button', { name: '保存配置', exact: true }).click();
    await page.getByText('配置已保存。', { exact: true }).waitFor(); assert.equal(await page.locator('[name=gallery_model]').count(), 0);
    assert.deepEqual(writes.find(value => value.path === '/_helper/api/admin/gallery/configs/1' && value.method === 'PUT').body, { name: malicious, model: 'new-model', key_id: 10, api_format: 'responses', reasoning_effort: 'xhigh', interval_minutes: 45, timeout_seconds: 600, max_output_tokens: 8192, enabled: false });
    assert.match(await row(1).innerText(), /new-model/); assert.match(await row(1).innerText(), /xhigh/); assert.equal(configs.get(2).model, 'kept-model', 'editing one row preserves other persisted jobs');
    await edit(1); assert.equal(await timeoutControl.inputValue(), '600');
    await page.locator('[name=gallery_enabled]').check(); await page.getByText('自动生成已开启。', { exact: true }).waitFor();
    assert.equal(writes.at(-1).body.timeout_seconds, 600, 'enabling preserves group timeout');
    assert.equal(writes.at(-1).body.max_output_tokens, 8192, 'enabling preserves the output budget a setup was saved with');
    assert.equal('prompt' in writes.at(-1).body, false, 'enabling does not send legacy config prompts');
    const geometry = await page.locator('.helper-gallery-admin-form .helper-switch').evaluate(label => { const track=label.querySelector('.switch').getBoundingClientRect(),caption=label.lastElementChild.getBoundingClientRect();return {width:track.width,left:caption.left,right:track.right}; });
    assert(geometry.width >= 40 && geometry.left >= geometry.right, 'switch track and label must not overlap');
    await page.locator('[name=gallery_enabled]').uncheck(); await page.getByText('自动生成已暂停。', { exact: true }).waitFor();
    const priorLogReads = logRequests.length;
    await page.locator('.helper-gallery-admin-form').getByRole('button', { name: '生成一轮', exact: true }).click(); await page.getByText('本轮生成已结束，可在「作品预览」查看作品。', { exact: true }).waitFor({ timeout: 8000 });
    assert.equal(logRequests.length, priorLogReads, 'the poll does not read an offscreen log section');
    await close(); await gotoSection('logs'); await failedRow.waitFor();
    assert.equal(logRequests.length, priorLogReads + 1, 'logs reload once when scrolled back into view after a config stops running');
    await gotoSection('configs'); assert.equal(writes.filter(value => value.path.endsWith('/run')).length, 1);
    const runsBeforeReset = writes.filter(value => value.path.endsWith('/run')).length;
    await edit(1); await timeoutControl.fill(''); await page.getByRole('button', { name: '保存配置', exact: true }).click();
    await page.getByText('配置已保存。', { exact: true }).waitFor();
    assert.equal(configs.get(1).timeout_seconds, null, 'clearing restores server default');
    assert.equal(writes.filter(value => value.path.endsWith('/run')).length, runsBeforeReset, 'timeout save never generates');
    await edit(1); assert.equal(await timeoutControl.inputValue(), ''); await close();
    await edit(2); assert.equal(await page.locator('.helper-gallery-admin-form .helper-gallery-admin-error').innerText(), '最近生成失败：模型服务暂不可用（诊断：http=503） · Request ID req-log-4');
    assert.equal(await page.getByRole('button', { name: '保存配置', exact: true }).isDisabled(), true); assert.equal(await page.locator('[name=gallery_enabled]').isEnabled(), true); await close();
    const originalFailure = { ...failedLog };
    Object.assign(failedLog, { reasoning_effort: 'medium', diagnostic: 'http=400', effort_hint: { key_id: 20, api_format: 'responses', levels: ['low','high','max'] } });
    await edit(2);
    const advice = page.locator('.helper-gallery-admin-form .helper-gallery-admin-error');
    await advice.filter({ hasText: '本次请求为 medium；该次网关列出的档位：low、high、max' }).waitFor();
    assert.equal(await page.locator('[name=gallery_reasoning_effort]').inputValue(), 'high', 'failure does not change the saved effort');
    await model.fill('different-model'); assert.doesNotMatch(await advice.innerText(), /网关列出/);
    await model.fill('kept-model'); await page.locator('[name=gallery_api_format]').selectOption('chat');
    assert.doesNotMatch(await advice.innerText(), /网关列出/); await close();
    failedLog.api_format = 'chat'; // the joined current config changed; the request snapshot did not
    await refresh();
    await Promise.all([page.waitForResponse(response => response.url().includes('/gallery/logs?')), gotoSection('logs')]);
    await failedRow.getByText(/本次请求接口 Responses/).waitFor();
    await failedRow.getByRole('button', { name: '复制该条诊断' }).click();
    assert.match(await page.evaluate(() => window.COPIED), /本次请求接口 responses/);
    await gotoSection('configs');
    delete failedLog.effort_hint; Object.assign(failedLog, originalFailure);
    await row(2).locator('[data-schedule]').click(); await page.getByText('自动生成已暂停。', { exact: true }).waitFor(); assert.equal(configs.get(2).enabled, false);
    await page.getByRole('button', { name: '新增配置', exact: true }).click(); const picker = page.getByRole('combobox', { name: '选择要添加的分组', exact: true });
    assert.equal(await picker.locator('option[value="1"]').count(), 1, 'existing groups are available exactly once');
    assert.match(await picker.locator('option[value="1"]').textContent(), /已有 7 个配置/, 'existing groups are explicitly marked, not silently re-added');
    assert.equal(await picker.inputValue(), ''); await picker.selectOption('4');
    await page.locator('[name=gallery_model]').waitFor(); assert.equal(await page.locator('[name=gallery_name]').inputValue(), '官方分组 4'); assert.equal(await page.getByRole('button', { name: '保存配置', exact: true }).isDisabled(), true);
    await page.getByText('此分组尚无可用 API Key。', { exact: false }).waitFor(); await close(); assert.equal(configs.has(4), false);
    await page.getByRole('button', { name: '新增配置', exact: true }).click(); await picker.selectOption('3'); await modelSelect().locator('option[value="new-group-model"]').waitFor({ state: 'attached' }); await modelSelect().selectOption('new-group-model');
    assert.equal(await budgetControl.inputValue(), '', 'a new setup leaves the output budget to the gateway'); assert.equal(await budgetControl.getAttribute('placeholder'), '由网关决定（不传参数）');
    assert.deepEqual(await effortOptions(), [['default', '不传参数'], ['minimal', 'minimal'], ['low', 'low（网关列出）'], ['medium', 'medium（网关列出）'], ['high', 'high（网关列出）'], ['xhigh', 'xhigh'], ['max', 'max']], 'the levels the model lists are marked where they are');
    await page.locator('[name=gallery_reasoning_effort]').selectOption('medium');
    rejectSave = true; await page.getByRole('button', { name: '保存配置', exact: true }).click(); await page.getByText('所选 Key 已失效，请刷新后重试。', { exact: true }).waitFor(); assert.equal(await page.locator('[name=gallery_model]').inputValue(), 'new-group-model'); rejectSave = false;
    await page.getByRole('button', { name: '保存配置', exact: true }).click(); await page.getByText('配置已保存。', { exact: true }).waitFor(); assert.equal(configs.get(51).reasoning_effort, 'medium'); assert.equal(configs.get(51).enabled, false); assert.equal(await page.locator('[data-gallery-group-id]').count(), 3);
    assert.deepEqual([writes.at(-1).path, writes.at(-1).method, writes.at(-1).body.group_id], ['/_helper/api/admin/gallery/configs', 'POST', 3]);
    assert.equal(writes.at(-1).body.max_output_tokens, null, 'a new setup saves its empty budget as null'); assert.equal(configs.get(51).max_output_tokens, null);
    await page.getByRole('button', { name: '新增配置', exact: true }).click(); await picker.selectOption('1');
    assert.equal(await page.locator('[name=gallery_key_id]').inputValue(), '10');
    assert.equal(await page.locator('[name=gallery_key_id] option[value="30"]').count(), 0);
    await model.fill('same-group-model'); await budgetControl.fill('4096'); await page.getByRole('button', { name: '保存配置', exact: true }).click(); await row(52).waitFor();
    assert.equal(configs.get(52).group_id, 1); assert.equal(configs.get(52).key_id, 10); assert.equal(configs.get(52).max_output_tokens, 4096, 'a typed budget is saved with the new setup');
    assert.equal(await card(1).locator('[data-gallery-config-id]').count(), 8);
    const slowPath = '**/_helper/api/admin/gallery/configs/1';
    let releaseDetail;
    await page.route(slowPath, route => { releaseDetail = () => route.fulfill({ json: detail(1) }); }, { times: 1 });
    const firstRequest = page.waitForRequest(request => request.url().endsWith('/gallery/configs/1'));
    await row(1).getByRole('button', { name: /^编辑配置 / }).click(); await firstRequest;
    await edit(52); const lateDetail = page.waitForResponse(response => response.url().endsWith('/gallery/configs/1'));
    await releaseDetail(); await (await lateDetail).finished();
    assert.equal(await model.inputValue(), 'same-group-model', 'late details cannot select a sibling config');
    await page.locator('[name=gallery_enabled]').check(); await page.getByText('自动生成已开启。', { exact: true }).waitFor();
    assert.equal(configs.get(1).enabled, false); assert.equal(configs.get(52).enabled, true);
    await close(); await row(52).locator('[data-schedule]').click(); await page.getByText('自动生成已暂停。', { exact: true }).waitFor();
    assert.equal(writes.at(-1).path, '/_helper/api/admin/gallery/configs/52/pause'); assert.equal(configs.get(52).enabled, false);
    await edit(52); await model.fill('draft'); acceptDialog = false; await page.keyboard.press('Escape');
    assert.equal(await page.evaluate(() => window.controller.canLeave()), false, 'a dirty editor guards navigation');
    assert.equal(await model.inputValue(), 'draft'); acceptDialog = true; await close();
    let releaseRun; holdRun = new Promise(resolve => { releaseRun = resolve; });
    const beforeRun = writes.length; acceptDialog = false;
    await more(52); await runButton(52).click(); assert.match(lastDialog, /实际消耗/); assert.equal(writes.length, beforeRun);
    acceptDialog = true; await more(52); await runButton(52).click();
    assert.equal(await runButton(1).isDisabled(), true);
    assert.equal(await row(52).getByRole('button', { name: '删除', includeHidden: true }).isDisabled(), true);
    releaseRun(); holdRun = null;
    await row(52).getByText('生成中', { exact: true }).waitFor();
    assert.equal(await page.locator('button').filter({ hasText: '终止本轮' }).evaluate(node => node.hidden), true, 'a standalone job has no round to stop');
    assert.equal(await runButton(1).isDisabled(), true);
    await page.getByText('本轮生成已结束，可在「作品预览」查看作品。', { exact: true }).waitFor();
    assert.equal(writes.at(-1).path, '/_helper/api/admin/gallery/configs/52/run');
    const sharedPanel = page.locator('.helper-gallery-comparison'); assert.equal(await sharedPanel.isVisible(), true); await gotoSection('comparison');
    await page.locator('[name=gallery_comparison_config_ids][value="1"]').check(); await page.locator('[name=gallery_comparison_config_ids][value="52"]').check(); assert.equal(await page.locator('[name=gallery_comparison_config_ids][value="2"]').isDisabled(), true);
    assert.match(await sharedPanel.innerText(), /门户只展示已勾选配置的作品，暂停同题定时不改变名单/);
    const commonPrompt = '所有分组请用 SVG 创作相同主题：海边落日。';
    assert.equal(await page.locator('[name=gallery_comparison_prompt]').inputValue(), '请生成一个精美、有创意、可交互的独立 HTML 或 SVG 作品。只输出完整代码，不使用外部资源。');
    await page.locator('[name=gallery_comparison_prompt]').fill(commonPrompt); await page.getByRole('button', { name: '保存同题设置', exact: true }).click(); await page.getByText('同题设置已保存。', { exact: true }).waitFor();
    assert.deepEqual(writes.find(value=>value.path.endsWith('/comparison')&&value.method==='PUT').body, { config_ids: [1,52], prompt: commonPrompt, interval_minutes: 30, enabled: false });
    await gotoSection('configs');
    assert.equal(await row(1).locator('[data-schedule],[data-run-config]').count(), 0, 'pausing a saved round never enables independent generation');
    const rosterWrites = writes.length;
    await selected(1).uncheck(); await selected(51).check();
    assert.match(await bulk.innerText(), /待加入 #51.*待移出 #1/);
    assert.equal(await row(1).locator('[data-run-config]').count(), 0, 'a draft removal is not an exit');
    assert.equal(await selected(52).isChecked(), true, 'selection is per configuration rather than per group');
    assert.deepEqual(comparisonConfig.config_ids, [1, 52]); assert.equal(writes.length, rosterWrites);
    await bulk.getByRole('button', { name: '恢复已保存名单' }).click();
    assert.equal(await selected(1).isChecked(), true); assert.equal(await selected(51).isChecked(), false);
    await row(1).getByRole('button', { name: '同题已暂停', exact: true }).click(); assert.equal(await inViewport(sharedPanel), true, 'membership link scrolls to shared settings');
    await edit(52); assert.equal(await page.locator('[name=gallery_prompt]').count(), 0); assert.equal(await page.locator('[name=gallery_reasoning_effort]').inputValue(), 'default');
    assert.equal(await timeoutControl.isVisible(), true, 'shared participants keep per-group timeout setting');
    await timeoutControl.fill('900'); await page.getByRole('button', { name: '保存配置', exact: true }).click(); await page.getByText('配置已保存。', { exact: true }).waitFor();
    assert.equal(configs.get(52).timeout_seconds, 900);
    assert.equal(writes.at(-1).body.max_output_tokens, 4096, 'changing the timeout of a shared participant keeps its saved budget');
    assert.equal('prompt' in writes.at(-1).body, false);
    await gotoSection('comparison'); await page.locator('[name=gallery_comparison_enabled]').check(); await page.getByText('同题定时已开启。', { exact: true }).waitFor(); await page.locator('[name=gallery_comparison_enabled]').uncheck(); await page.getByText('同题定时已暂停，当前一轮会继续完成。', { exact: true }).waitFor();
    // A run that finished while the log section was offscreen reloads once invalidated and scrolled into view.
    await gotoSection('configs');
    logItems.unshift({ ...failedLog, id: 6, config_name: '关闭期间完成的配置', summary: null, diagnostic: null, error: '模型网关限流或额度受限（HTTP 429），本次不会自动重试' });
    const readsBeforeRefresh = logRequests.length;
    await refresh();
    assert.equal(logRequests.length, readsBeforeRefresh, 'refreshing while logs are offscreen defers the log read');
    await Promise.all([page.waitForResponse(response => response.url().includes('/gallery/logs?')), gotoSection('logs')]);
    await logs.getByText('关闭期间完成的配置').waitFor(); logItems.shift();
    await failedRow.waitFor(); const beforeComparisonLogReads = logRequests.length;
    await gotoSection('comparison');
    const beforeRound = writes.length; acceptDialog = false;
    await sharedPanel.getByRole('button', { name: '同题生成一轮', exact: true }).click();
    assert.match(lastDialog, /实际消耗/); assert.equal(writes.length, beforeRound); acceptDialog = true;
    await sharedPanel.getByRole('button', { name: '同题生成一轮', exact: true }).click();
    await sharedPanel.getByRole('button', { name: '终止本轮' }).waitFor();
    await gotoSection('logs'); await failedRow.waitFor(); const openLogReads = logRequests.length;
    assert.equal(openLogReads, beforeComparisonLogReads, 'scrolling back to already-loaded logs does not re-read');
    await Promise.all([
      page.waitForResponse(response => response.url().includes('/gallery/logs?')),
      sharedPanel.getByText('本轮同题对比已结束，可在「作品预览」查看各配置的作品。', { exact: true }).waitFor({ state: 'attached', timeout: 8000 }),
    ]);
    assert.equal(comparisonRound.status, 'partial');
    await failedRow.waitFor(); assert.equal(logRequests.length, openLogReads + 1, 'a round refreshes the visible log section once'); await gotoSection('comparison');
    // Every round here is simulated locally. Distinguish a stale tab's stop from a
    // subsequent explicit stop, and keep the form locked through the status read-back.
    const sharedRun = sharedPanel.getByRole('button', { name: '同题生成一轮', exact: true });
    const stop = sharedPanel.getByRole('button', { name: '终止本轮', exact: true });
    const prompt = sharedPanel.locator('[name=gallery_comparison_prompt]');
    const participant = value => sharedPanel.locator(`[name=gallery_comparison_config_ids][value="${value}"]`);
    const saveShared = sharedPanel.getByRole('button', { name: '保存同题设置', exact: true });
    await participant(51).check(); await saveShared.click(); await sharedPanel.getByText('同题设置已保存。', { exact: true }).waitFor();
    autoFinishRound = false; await sharedRun.click(); await stop.waitFor();
    const staleID = comparisonRound.id, beforeStops = writes.length;
    acceptDialog = false; await stop.click(); assert.match(lastDialog, /已完成的作品会保留.*排队中的任务不会再开始.*上游的请求仍可能计费/);
    assert.equal(writes.length, beforeStops); acceptDialog = true;
    let releaseStop;
    holdStop = new Promise(resolve => { releaseStop = resolve; });
    const stopRequest = () => page.waitForRequest(request => request.method() === 'POST' && request.url().endsWith('/stop'));
    await Promise.all([stopRequest(), stop.click()]);
    comparisonRound.id = ++roundSequence; // a different round started before the stale POST reached the server
    releaseStop(); holdStop = null;
    await sharedPanel.getByText('该轮次已不存在，请刷新后查看当前轮次', { exact: true }).waitFor();
    assert.deepEqual(writes.slice(beforeStops).map(w => w.path), [`/_helper/api/admin/gallery/comparison/rounds/${staleID}/stop`]);
    assert.equal(await prompt.isDisabled(), true); assert.equal(await participant(51).isDisabled(), true);
    // Loading the catalog during a round can leave a participant's row marked as running.
    const currentID = comparisonRound.id, [first, active] = comparisonRound.items;
    first.status = 'success'; active.status = 'running'; configs.get(active.config_id).running = true;
    await refresh(); await row(active.config_id).getByText('生成中', { exact: true }).waitFor({ state: 'attached' });
    holdStop = new Promise(resolve => { releaseStop = resolve; });
    await Promise.all([stopRequest(), stop.click()]); assert.match(lastDialog, new RegExp(`第 ${currentID} 轮`));
    assert.equal(await stop.isDisabled(), true); assert.equal(await saveShared.isDisabled(), true);
    let returnStatus, readStarted;
    const reading = new Promise(resolve => { readStarted = resolve; });
    await page.route('**/_helper/api/admin/gallery/comparison', route => { returnStatus = () => route.fulfill({ status: 503, json: { detail: '状态暂不可用' } }); readStarted(); }, { times: 1 });
    releaseStop(); holdStop = null; await reading;
    assert.equal(await prompt.isDisabled(), true, 'the POST alone does not unlock the form');
    await returnStatus(); await sharedPanel.getByText('未能刷新生成状态：状态暂不可用 请重新打开智商检测确认。', { exact: true }).waitFor();
    assert.equal(await participant(51).isDisabled(), true, 'a failed read-back leaves the form locked');
    await sharedPanel.getByText('本轮已中断，已完成的作品已保留。', { exact: true }).waitFor();
    assert.deepEqual(writes.slice(beforeStops).map(w => w.path), [staleID, currentID].map(value => `/_helper/api/admin/gallery/comparison/rounds/${value}/stop`), 'only reads are retried');
    await stop.waitFor({ state: 'hidden' }); await row(active.config_id).getByText('生成中', { exact: true }).waitFor({ state: 'detached' });
    const result = sharedPanel.locator('.helper-gallery-admin-round-details'); await result.locator('summary').click();
    assert.match(await result.innerText(), /已中断 2 项 · 成功 1 \/ 3/);
    assert.equal(await result.getByText('已中断', { exact: true }).count(), 2);
    assert.equal(await result.getByText('已完成', { exact: true }).count(), 1);
    assert.equal(await result.getByText('等待生成', { exact: true }).count(), 0);
    await participant(52).uncheck(); await prompt.fill(commonPrompt + ' 修改后'); await saveShared.click();
    await sharedPanel.getByText('同题设置已保存。', { exact: true }).waitFor();
    assert.deepEqual(writes.at(-1).body, { config_ids: [1, 51], prompt: commonPrompt + ' 修改后', interval_minutes: 30, enabled: false });
    assert.equal(comparisonRound.prompt, commonPrompt, 'edits do not rewrite the stopped round');
    assert.match(await result.locator('summary').innerText(), /成功 1 \/ 3/, 'management keeps the entire previous round after a participant leaves');
    await capture(page, 'saved-comparison-roster.png');
    autoFinishRound = true;
    await page.locator('[name=gallery_comparison_prompt]').fill(commonPrompt+' 保留编辑。'); rejectComparison=true; await page.getByRole('button',{name:'保存同题设置',exact:true}).click(); await page.getByText('同题设置暂时无法保存，请重试。',{exact:true}).waitFor(); assert.equal(await page.locator('[name=gallery_comparison_prompt]').inputValue(),commonPrompt+' 保留编辑。'); rejectComparison=false;
    await page.getByRole('button',{name:'退出同题配置',exact:true}).click(); await page.getByText('已退出同题配置，作品已保留。',{exact:true}).waitFor(); assert.equal(comparisonConfig,null); assert.equal(comparisonRound.items.length,3); assert.match(await row(1).innerText(),/已暂停/);
    assert.match(lastDialog, /门户将按分组权限展示所有配置的保留作品/);
    await gotoSection('configs'); await more(52); await row(52).getByRole('button',{name:/^查看配置 /}).click();
    await page.waitForFunction(()=>window.VIEW_CREATED===true && window.VIEW_CREATES===1 && window.VIEW_SOURCE===52);
    assert.equal(await inViewport(section('preview')), true, 'row work action scrolls to the preview section');
    await gotoSection('configs'); await gotoSection('preview');
    assert.equal(await page.evaluate(() => window.VIEW_CREATES), 1, 'scrolling back to preview reuses the existing viewer');
    await gotoSection('configs'); await more(52);
    const remove = page.getByRole('button', { name: '删除', exact: true }), beforeDelete = writes.length;
    acceptDialog = false; await remove.click(); assert.match(lastDialog, /将同时删除该配置下的全部历史作品，且不可恢复/); assert.equal(writes.length, beforeDelete);
    acceptDialog = true; rejectDelete = true; await edit(52); await model.fill('pending'); await remove.click(); await page.getByText('正在生成，不能删除此配置。', { exact: true }).waitFor(); assert.equal(await model.inputValue(), 'pending');
    rejectDelete = false;
    await page.route('**/_helper/api/admin/gallery/comparison', route => route.fulfill({ status: 503, json: { detail: '读取失败' } }), { times: 1 });
    await remove.click(); await page.getByText('配置和历史作品已删除，但预览或同题列表未能刷新。请重新打开智商检测。', { exact: true }).waitFor();
    assert.equal(writes.at(-1).path, '/_helper/api/admin/gallery/configs/52'); assert.equal(writes.at(-1).method, 'DELETE'); assert.equal(configs.has(52), false); assert.equal(configs.get(1).model, 'new-model');
    assert.equal(await card(1).locator('[data-gallery-config-id]').count(), 7);
    await edit(1); await typeModel('unsaved model retained'); await refresh(); assert.equal(await customModel().inputValue(),'unsaved model retained'); assert.equal(await modelSelect().inputValue(),'__custom__'); await close();
    configs.get(2).enabled=true; failOptions=true; await refresh(); await page.getByText('分组目录暂不可用：',{exact:false}).waitFor(); assert.equal(await page.locator('[data-gallery-group-id]').count(),3); assert.equal(await page.getByRole('button',{name:'新增配置',exact:true}).isDisabled(),true);
    assert.equal(await badge.count(), 0, 'a failed directory refresh does not show a stale platform');
    await row(2).locator('[data-schedule]').click(); await page.getByText('自动生成已暂停。',{exact:true}).waitFor(); assert.equal(configs.get(2).enabled,false,'options failure cannot prevent stopping an existing job');
    failOptions=false; failCatalog=true; await refresh(); await page.getByText('已保存分组目录暂不可用，请稍后刷新。',{exact:true}).waitFor(); assert.equal(await page.locator('[data-gallery-group-id]').count(),3,'cached records remain visible'); assert.equal(await page.getByRole('button',{name:'新增配置',exact:true}).isDisabled(),true,'unconfirmed saved catalog cannot create over an unknown job'); await page.reload(); await page.getByText('无法确认已有配置，请刷新后重试。',{exact:true}).waitFor(); assert.equal(await page.locator('[name=gallery_model]').count(),0); assert.equal(await page.getByRole('button',{name:'新增配置',exact:true}).isDisabled(),true);
    failCatalog=false; await retry(); await row(1).waitFor(); assert.match(await row(1).innerText(),/new-model/); assert.match(await row(1).innerText(),/xhigh/);
    await page.setViewportSize({width:390,height:844}); await page.evaluate(()=>document.documentElement.classList.add('dark')); await page.waitForTimeout(350); assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true); await capture(page, 'saved-groups-mobile-dark.png');
    await edit(1); await capture(page, 'single-group-editor-mobile.png'); assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true); await close();
    await page.setViewportSize({ width: 320, height: 710 });
    assert.equal(await badge.isVisible(), true);
    assert.deepEqual(await badgeColors(), ['rgba(49, 46, 129, 0.3)', 'rgb(129, 140, 248)'], 'compiled dark indigo-900/30 and indigo-400 colors');
    assert.equal(await row(1).locator('[data-platform], .helper-gallery-identity').evaluateAll(nodes => nodes.length === 3 && nodes.every(node => {
      const cell = node.closest('td').getBoundingClientRect(), rect = node.getBoundingClientRect();
      return rect.left >= cell.left && rect.right <= cell.right && node.scrollWidth <= node.clientWidth;
    })), true, 'platform and aliases fit the dark, narrow card');
    for (const key of ['configs', 'comparison', 'preview', 'logs']) {
      await gotoSection(key);
      if (key === 'preview') await page.waitForFunction(() => window.VIEW_CREATED === true);
      if (key === 'logs') await failedRow.waitFor();
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, `320px ${key} section does not overflow`);
    }
    const mobileCards = await page.locator('.helper-gallery-admin-catalog .card, #gallery-comparison, #gallery-preview, #gallery-logs').evaluateAll(nodes => nodes.map(node => {
      const r = node.getBoundingClientRect();
      return { x: Math.round(r.x), width: Math.round(r.width) };
    }));
    assert.equal(mobileCards.length, 4);
    assert.equal(mobileCards.every(box => box.x === mobileCards[0].x && box.width === mobileCards[0].width), true, 'all four cards align on 320px mobile');
    const mobileLogReads = logRequests.length;
    await gotoSection('configs'); await gotoSection('preview'); await gotoSection('logs');
    assert.equal(await page.evaluate(() => window.VIEW_CREATES), 1, 'scrolling back to preview on mobile reuses the ready viewer');
    assert.equal(logRequests.length, mobileLogReads, 'scrolling back to logs on mobile does not re-read');
    await gotoSection('configs');
    await more(1);
    assert.equal(await row(1).locator('.helper-gallery-more').evaluate(node => { const rect = node.getBoundingClientRect(); return rect.left >= 0 && rect.right <= innerWidth && rect.top >= 0 && rect.bottom <= innerHeight; }), true, 'mobile menu fits the viewport');
    await page.keyboard.press('Escape'); await edit(1);
    assert.equal(await page.locator('dialog.helper-gallery-admin-editor').evaluate(node => node.scrollWidth <= node.clientWidth && node.querySelector('.modal-body').scrollWidth <= node.querySelector('.modal-body').clientWidth), true);
    await close();
    await page.setViewportSize({ width: 1440, height: 1100 }); await page.evaluate(() => document.documentElement.classList.remove('dark'));
    // An opened last-round list must survive the run polling below: it is re-rendered for shared data only.
    await gotoSection('comparison');
    const roundDetails = page.locator('details.helper-gallery-admin-round-details');
    if (await roundDetails.getAttribute('open') === null) await roundDetails.locator(':scope > summary').click();
    assert.notEqual(await roundDetails.getAttribute('open'), null, 'the last round starts expanded');
    // A run started by the scheduler after the catalog was loaded is only noticed through a detail read:
    // opening the editor must keep reading until it ends, or every run button stays disabled. The same
    // configuration can be started again later; a finished poll must not count as a running one.
    const editorRun = page.locator('.helper-gallery-admin-form').getByRole('button', { name: '生成一轮', exact: true });
    for (let cycle = 0; cycle < 2; cycle++) {
      configs.get(1).running = true; runReads = 0;
      await edit(1);
      assert.equal(await editorRun.isDisabled(), true, 'the editor opens on the active scheduled run');
      assert.equal(await runButton(51).isDisabled(), true, 'the single slot stays taken');
      await page.waitForFunction(() => [...document.querySelectorAll('.helper-gallery-admin-form button')].some(node => node.textContent.includes('生成一轮') && !node.disabled), null, { timeout: 8000 });
      assert.equal(await runButton(51).isEnabled(), true, 'the finished run releases the slot without a manual refresh');
      if (!cycle) {
        assert.notEqual(await roundDetails.getAttribute('open'), null, 'run polling leaves the opened round expanded');
        configs.get(1).running = false; runReads = 0; await close();
      }
    }
    configs.get(1).running = false; runReads = 0;
    // A poll response that arrives after a pause is stale: it must not switch the saved schedule back on,
    // or the next save would restart the timer.
    configs.get(1).enabled = true; await refresh(); await page.waitForFunction(() => document.querySelector('[name=gallery_enabled]')?.checked === true);
    const toggle = page.locator('[name=gallery_enabled]');
    const firstRead = page.waitForResponse(response => response.url().endsWith('/gallery/configs/1') && response.request().method() === 'GET'); firstRead.catch(() => {}); // keep a later failure from being masked by this pending wait
    await editorRun.click(); await page.getByText('任务已提交，正在等待生成结果…', { exact: true }).waitFor(); await firstRead;
    runReads = 0; // The fixture ends a run on its second read; the held read must still report an active run.
    let releaseRead, readHeld; const heldRead = new Promise(resolve => { releaseRead = resolve; }), pollInFlight = new Promise(resolve => { readHeld = resolve; });
    await page.route('**/_helper/api/admin/gallery/configs/1', async route => { const response = await route.fetch(); readHeld(); await heldRead; await route.fulfill({ response }); }, { times: 1 });
    await pollInFlight; // the periodic read now holds the pre-pause state
    await toggle.uncheck(); await page.getByText('自动生成已暂停。', { exact: true }).waitFor(); assert.equal(configs.get(1).enabled, false);
    const staleArrived = page.waitForResponse(response => response.url().endsWith('/gallery/configs/1') && response.request().method() === 'GET'); staleArrived.catch(() => {}); // keep a later failure from being masked by this pending wait
    releaseRead();
    await staleArrived; await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    assert.equal(await page.locator('[name=gallery_enabled]').isChecked(), false, 'a stale poll read cannot restore a paused schedule');
    await page.getByText('本轮生成已结束，可在「作品预览」查看作品。', { exact: true }).waitFor({ timeout: 8000 });
    assert.equal(await page.locator('[name=gallery_enabled]').isChecked(), false, 'the finished run leaves the schedule paused');
    await close(); configs.get(1).running = false; runReads = 0;
    // A pause that fails invalidates nothing: the poll read already in flight still applies and the
    // active run is read to its end instead of leaving every run button disabled.
    configs.get(1).enabled = true; await edit(1); await page.waitForFunction(() => document.querySelector('[name=gallery_enabled]')?.checked === true);
    const secondRead = page.waitForResponse(response => response.url().endsWith('/gallery/configs/1') && response.request().method() === 'GET'); secondRead.catch(() => {}); // keep a later failure from being masked by this pending wait
    await editorRun.click(); await page.getByText('任务已提交，正在等待生成结果…', { exact: true }).waitFor(); await secondRead;
    runReads = 0;
    let releaseAgain, readHeldAgain; const heldAgain = new Promise(resolve => { releaseAgain = resolve; }), inFlightAgain = new Promise(resolve => { readHeldAgain = resolve; });
    await page.route('**/_helper/api/admin/gallery/configs/1', async route => { const response = await route.fetch(); readHeldAgain(); await heldAgain; await route.fulfill({ response }); }, { times: 1 });
    await inFlightAgain;
    // A fast 503 can restore the switch before uncheck() verifies its transient state.
    // Check the rejected request and the actual rollback instead.
    rejectPause = true;
    const [rejected] = await Promise.all([
      page.waitForResponse(r => r.url().endsWith('/gallery/configs/1/pause') && r.request().method() === 'POST'),
      toggle.click(),
    ]);
    assert.equal(rejected.status(), 503);
    await page.getByText('暂停失败，请稍后重试。', { exact: true }).waitFor();
    assert.equal(await toggle.isChecked(), true, 'a failed pause restores the switch before the next poll');
    rejectPause = false;
    releaseAgain();
    await page.getByText('本轮生成已结束，可在「作品预览」查看作品。', { exact: true }).waitFor({ timeout: 8000 });
    assert.equal(await toggle.isChecked(), true, 'the failed pause leaves the schedule as it was');
    await close(); configs.get(1).running = false; runReads = 0;
    // A round holding a blocked legacy config is never requested, by hand or when its timer is
    // switched on. The panel names the configuration; adjusting the participants restores the round.
    const sharedForm = page.locator('form.helper-gallery-comparison-form'), comparisonSummary = sharedPanel.locator(':scope > .card-header .caption');
    await gotoSection('comparison');
    await page.locator('[name=gallery_comparison_config_ids][value="63"]').check(); await page.locator('[name=gallery_comparison_config_ids][value="64"]').check();
    assert.match(await page.locator('label.check-chip').filter({ has: page.locator('[name=gallery_comparison_config_ids][value="63"]') }).innerText(), /#63（档位重复）/);
    await page.getByRole('button', { name: '保存同题设置', exact: true }).click(); await page.getByText('同题设置已保存。', { exact: true }).waitFor();
    assert.deepEqual(comparisonConfig.config_ids, [63, 64]);
    await sharedForm.getByText('配置 #63 的旧「关闭」思考强度现按「默认」使用，与同分组另一配置的模型、Key、接口格式和档位重复；本轮不会生成，也不会开启定时。请调整参测配置，或为其选择不同思考强度。', { exact: true }).waitFor();
    assert.equal(await page.getByRole('button', { name: '同题生成一轮', exact: true }).isDisabled(), true);
    assert.equal(await page.locator('[name=gallery_comparison_enabled]').isDisabled(), true);
    // The saved switch and the next-run time agree with the refusal: no upcoming round is promised.
    await page.getByText('参测配置的旧「关闭」档位与同分组另一配置重复，本轮不会按定时生成；请调整参测配置或为其选择不同档位。', { exact: true }).waitFor();
    assert.match(await comparisonSummary.innerText(), /2 个参与配置 · 定时已暂停 · 档位重复$/);
    await capture(page, 'legacy-none-comparison-conflict.png');
    const comparisonRunsBefore = writes.filter(value => value.path.endsWith('/comparison/run')).length;
    // Resolving the pair by the other setup's edit refreshes the saved round as well: the panel stops
    // refusing and an unsaved draft survives, without leaving the comparison or reloading by hand.
    // Nothing is generated here; only the button is checked.
    await page.locator('[name=gallery_comparison_prompt]').fill(commonPrompt + ' 未保存草稿');
    await edit(64); await page.locator('[name=gallery_reasoning_effort]').selectOption('high');
    // The editor closes only after the save and the conflict refresh have both completed.
    await page.getByRole('button', { name: '保存配置', exact: true }).click(); await page.locator('[name=gallery_model]').waitFor({ state: 'hidden', timeout: 8000 });
    await gotoSection('comparison'); assert.equal(await sharedForm.locator('.helper-gallery-admin-conflict').innerText(), '');
    assert.equal(await sharedForm.getByText('参测配置的旧「关闭」档位与同分组另一配置重复，本轮不会按定时生成；请调整参测配置或为其选择不同档位。', { exact: true }).count(), 0);
    assert.doesNotMatch(await comparisonSummary.innerText(), /档位重复/);
    assert.doesNotMatch(await row(63).innerText(), /档位重复/);
    assert.equal(await page.locator('[name=gallery_comparison_prompt]').inputValue(), commonPrompt + ' 未保存草稿', 'an unsaved comparison draft survives the refresh');
    // With an unsaved draft the run button stays disabled by design; committing the draft shows the round is allowed again.
    await page.getByRole('button', { name: '保存同题设置', exact: true }).click();
    await page.waitForFunction(() => [...document.querySelectorAll('button')].some(node => node.textContent.includes('同题生成一轮') && !node.disabled), null, { timeout: 8000 });
    assert.deepEqual(comparisonConfig.config_ids, [63, 64]);
    await page.getByRole('button', { name: '退出同题配置', exact: true }).click(); await page.getByText('已退出同题配置，作品已保留。', { exact: true }).waitFor(); assert.equal(comparisonConfig, null);
    // Outside a comparison, deleting the other setup recovers the blocked row the same way.
    await gotoSection('configs'); assert.match(await row(65).innerText(), /档位重复/); assert.equal(await runButton(65).isDisabled(), true);
    await more(66); await row(66).getByRole('button', { name: '删除', exact: true }).click(); await page.getByText('配置和历史作品已删除。', { exact: true }).waitFor();
    assert.equal(configs.has(66), false); assert.doesNotMatch(await row(65).innerText(), /档位重复/); assert.equal(await runButton(65).isDisabled(), false, 'the row blocked by the deleted setup recovers on its own');
    assert.equal(writes.filter(value => value.path.endsWith('/comparison/run')).length, comparisonRunsBefore, 'no round was requested while a conflict was being resolved');
    // Past runs keep the level they were sent with, including the retired one, in the row and in the copy.
    const noneLog = { ...otherLog, id: 7, config_id: 61, config_name: '旧关闭档位', model: 'legacy-model', api_format: 'chat', reasoning_effort: 'none', status: 'failed', error: '模型输出在到达长度上限时被截断，未得到可展示的作品；可降低思考强度、缩短提示词或更换模型，本次不会自动重试', diagnostic: 'chat items=message parts=text thought=0 status=length reason=-', summary: null };
    logItems.unshift(noneLog);
    try {
      await Promise.all([page.waitForResponse(response => response.url().includes('/gallery/logs?')), gotoSection('logs')]);
      const historyRow = logs.getByRole('row').filter({ hasText: '旧关闭档位' }); await historyRow.waitFor();
      assert.match(await historyRow.innerText(), /legacy-model · none · 当前接口 Chat Completions/);
      await historyRow.getByRole('button', { name: '复制该条诊断' }).click();
      assert.match(await page.evaluate(() => window.COPIED), /配置「旧关闭档位」#61（[\s\S]*思考强度 none[\s\S]*诊断：chat items=message parts=text thought=0 status=length reason=-$/);
    } finally { logItems.shift(); await gotoSection('configs'); }
    // ---- Model modelPicker -------------------------------------------------------
    // The modelPicker reads what each Key really lists. A reply for a Key left meanwhile arrives late
    // and is dropped; the name on screen is kept, never swapped for a listed one.
    keys.push({ id: 11, name: 'Secondary team key', group_id: 1, group_name: '第一组' });
    await refresh();
    await edit(1);
    const modelPicker = modelSelect(), keyControl = page.locator('[name=gallery_key_id]'), effortControl = page.locator('[name=gallery_reasoning_effort]');
    const modelHints = page.locator('.helper-gallery-admin-form .helper-gallery-admin-model-hint');
    await modelPicker.locator('option[value="legacy-model"]').waitFor({ state: 'attached' });
    assert.equal(await customModel().inputValue(), 'new-model', 'a saved name outside the list stays an explicit custom value');
    assert.match(await modelHints.first().innerText(), /new-model 不在该 Key 的清单中，已按原样保留/);
    await modelPicker.selectOption('legacy-model');
    assert.deepEqual(await effortOptions(), [['default', '不传参数'], ['minimal', 'minimal'], ['low', 'low（网关列出）'], ['medium', 'medium'], ['high', 'high（网关列出）'], ['xhigh', 'xhigh'], ['max', 'max']], 'listed levels are marked in place');
    assert.equal(await effortControl.inputValue(), 'xhigh', 'choosing a model does not move the saved level');
    assert.match(await modelHints.last().innerText(), /模型档位（网关列出）：low、high · 模型默认档位 high/);
    assert.match(await modelHints.last().innerText(), /当前选择 xhigh 不在上述档位中，已按原样保留/);
    assert.doesNotMatch(await page.locator('.helper-gallery-admin-form').innerText(), /已生效|已应用/);
    // Choosing the custom field from a listed model is deliberate: the name can be edited from there.
    await modelPicker.selectOption('__custom__');
    assert.equal(await customModel().isVisible(), true); assert.equal(await customModel().isEditable(), true);
    await customModel().fill('variant-of-listed');
    assert.equal(await modelPicker.inputValue(), '__custom__'); assert.equal(await customModel().inputValue(), 'variant-of-listed');
    assert.equal(await effortControl.inputValue(), 'xhigh', 'switching to a custom name does not move the saved level');
    await modelPicker.selectOption('legacy-model');
    assert.equal(await customModel().isVisible(), false); assert.equal(await customModel().isDisabled(), true, 'a hidden custom field cannot block saving');
    const modelsPath = '**/_helper/api/admin/gallery/groups/1/models?key_id=11';
    let releaseModels; const heldModels = new Promise(resolve => { releaseModels = resolve; });
    await page.route(modelsPath, async route => { await heldModels; await route.fulfill({ json: { models: modelLists.get('1:11') } }); }, { times: 1 });
    await keyControl.selectOption('11'); await modelHints.first().filter({ hasText: '正在读取模型清单' }).waitFor();
    assert.equal(await modelPicker.inputValue(), 'legacy-model', 'the name stays while another list is loading');
    await keyControl.selectOption('10'); await modelPicker.locator('option[value="gpt-sample"]').waitFor({ state: 'attached' });
    const lateList = page.waitForResponse(response => response.url().endsWith('/gallery/groups/1/models?key_id=11'));
    releaseModels(); await (await lateList).finished();
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    assert.deepEqual(await modelPicker.locator('option').evaluateAll(nodes => nodes.map(node => node.value)), ['', 'legacy-model', 'gpt-sample', '__custom__'], 'a late reply for the Key left meanwhile cannot overwrite the current list');
    assert.equal(await modelPicker.inputValue(), 'legacy-model');
    // The same reply for the Key still chosen is applied, and keeps a name typed after it was requested.
    await refresh();
    const heldListAgain = new Promise(resolve => { releaseModels = resolve; });
    await page.route(modelsPath, async route => { await heldListAgain; await route.fulfill({ json: { models: modelLists.get('1:11') } }); }, { times: 1 });
    await keyControl.selectOption('11'); await modelHints.first().filter({ hasText: '正在读取模型清单' }).waitFor();
    await typeModel('typed-late');
    const currentList = page.waitForResponse(response => response.url().endsWith('/gallery/groups/1/models?key_id=11'));
    releaseModels(); await (await currentList).finished();
    await modelPicker.locator('option[value="only-on-key-11"]').waitFor({ state: 'attached' });
    assert.deepEqual(await modelPicker.locator('option').evaluateAll(nodes => nodes.map(node => node.value)), ['', 'only-on-key-11', '__custom__']);
    assert.equal(await customModel().inputValue(), 'typed-late', 'a name typed while the list was loading is kept');
    assert.equal(await effortControl.inputValue(), 'xhigh', 'an arriving list never moves the saved level');
    await modelPicker.selectOption('only-on-key-11');
    assert.deepEqual(await effortOptions(), [['default', '不传参数'], ['minimal', 'minimal（目录建议）'], ['low', 'low（目录建议）'], ['medium', 'medium（目录建议）'], ['high', 'high（目录建议）'], ['xhigh', 'xhigh'], ['max', 'max']], 'levels taken from the public catalog say so');
    assert.equal(await effortControl.inputValue(), 'xhigh', 'the model default does not replace the saved level');
    assert.match(await modelHints.last().innerText(), /模型档位（目录建议）：minimal、low、medium、high · 模型默认档位 medium/);
    // A list that cannot be read leaves the name alone and says so; nothing is picked instead.
    failModels = '1:10'; await keyControl.selectOption('10');
    await modelHints.first().filter({ hasText: '模型清单读取失败：模型清单暂不可用。' }).waitFor();
    assert.equal(await modelPicker.inputValue(), 'only-on-key-11');
    failModels = null; await modelHints.first().getByRole('button', { name: '重试', exact: true }).click();
    await modelPicker.locator('option[value="gpt-sample"]').waitFor({ state: 'attached' });
    assert.equal(await modelPicker.inputValue(), '__custom__'); assert.equal(await customModel().inputValue(), 'only-on-key-11', 'a model missing from the list becomes an explicit custom value');
    await capture(page, 'model-modelPicker.png');
    await close(); keys = keys.filter(key => key.id !== 11);
    // ---- Test flag ----------------------------------------------------------
    // A setup without a matching test cannot switch its timer on or newly join a comparison. It
    // still runs by hand, and testing it is what clears the flag.
    configs.get(1).test_required = true; configs.get(51).test_required = true;
    await refresh();
    await row(1).getByText('需测试', { exact: true }).waitFor();
    assert.equal(await runButton(65).isDisabled(), false, 'an untested setup may still run by hand');
    await edit(1);
    const scheduleSwitch = page.locator('[name=gallery_enabled]');
    // Its timer is still on from the earlier polls: switching off stays available, switching on does not.
    assert.equal(await scheduleSwitch.isDisabled(), false, 'an untested setup can still be switched off');
    await scheduleSwitch.uncheck(); await page.getByText('自动生成已暂停。', { exact: true }).waitFor(); assert.equal(configs.get(1).enabled, false);
    assert.equal(await scheduleSwitch.isDisabled(), true, 'an untested setup cannot switch its timer on');
    assert.equal(await formRun().isDisabled(), false, 'a deliberate single round is not gated by the test');
    await page.getByText('当前设置尚未通过测试生成：开启定时或新加入同题对比前，请先「测试生成」。', { exact: true }).waitFor();
    await close(); await gotoSection('comparison');
    assert.equal(await participant(1).isDisabled(), true, 'an untested setup cannot be newly checked');
    assert.match(await page.locator('label.check-chip').filter({ has: page.locator('[name=gallery_comparison_config_ids][value="1"]') }).innerText(), /#1（需测试）$/);
    await edit(1);
    // ---- Test generation ----------------------------------------------------
    const testDialog = page.getByRole('dialog', { name: '测试生成', exact: true });
    const startTest = () => testDialog.getByRole('button', { name: '开始测试', exact: true });
    const closeTest = async () => { await testDialog.getByRole('button', { name: '关闭', exact: true }).click(); await testDialog.waitFor({ state: 'detached' }); };
    const testPosts = () => writes.filter(value => value.path === '/_helper/api/admin/gallery/test').length;
    const testBodies = () => writes.filter(value => value.path === '/_helper/api/admin/gallery/test').map(value => value.body);
    const formTest = () => page.locator('.helper-gallery-admin-form').getByRole('button', { name: '测试生成', exact: true });
    assert.equal(await formTest().isDisabled(), false);
    await page.locator('[name=gallery_name]').fill('未保存的名称');
    const viewRefreshes = await page.evaluate(() => window.VIEW_REFRESHES || 0);
    await formTest().click(); await testDialog.waitFor();
    assert.match(await testDialog.innerText(), /模型\s+new-model[\s\S]*API Key\s+Primary team key[\s\S]*思考强度\s+xhigh[\s\S]*最大输出 Token\s+8192 Token/);
    // Cancelling the confirmation sends nothing; a double click sends the paid request once.
    acceptDialog = false; let posts = testPosts();
    await startTest().click();
    assert.match(lastDialog, /调用模型 new-model（Key：Primary team key，思考强度 xhigh，最大输出 Token 8192）[\s\S]*实际消耗该分组 Key 的额度/);
    assert.equal(testPosts(), posts, 'a cancelled confirmation sends nothing'); acceptDialog = true;
    assert.equal(await startTest().isEnabled(), true);
    testHolds = 1;
    await startTest().dblclick();
    await testDialog.getByText(/^正在生成，已等待/).waitFor();
    assert.equal(testPosts(), posts + 1, 'a double click sends one paid request');
    // A catalog refresh while the test runs must not silence the poll that reads its result.
    await page.evaluate(() => window.controller.refresh());
    assert.deepEqual(writes.at(-1).body, { group_id: 1, model: 'new-model', key_id: 10, api_format: 'responses', reasoning_effort: 'xhigh', timeout_seconds: null, max_output_tokens: 8192 }, 'the draft on screen is what gets tested, the saved budget included');
    // The server has one generation slot: while a test runs nothing else starts, from any button.
    assert.equal(await startTest().isDisabled(), true); assert.equal(await formRun().isDisabled(), true);
    assert.equal(await row(51).locator('[data-test-config]').isDisabled(), true); assert.equal(await runButton(65).isDisabled(), true);
    await testDialog.getByText('测试通过', { exact: true }).waitFor({ timeout: 8000 });
    assert.equal(await testDialog.getByText('生成成功', { exact: true }).count(), 1);
    const preview = testDialog.locator('iframe.helper-gallery-artwork');
    assert.equal(await preview.getAttribute('sandbox'), ''); assert.equal(await preview.getAttribute('allow'), null);
    assert.equal(await testDialog.locator('.helper-gallery-test-preview h1').count(), 0, 'the reply is not inserted into the page');
    await preview.elementHandle().then(handle => handle.contentFrame()).then(frame => frame.locator('h1').waitFor());
    assert.equal(await page.evaluate(() => window.PWNED), undefined);
    assert.match(await testDialog.innerText(), /通过只表示以上设置能生成可展示的作品，不保证其他提示词的结果。/);
    assert.doesNotMatch(await testDialog.innerText(), /已验证/);
    assert.equal(await page.locator('[name=gallery_name]').inputValue(), '未保存的名称', 'a finished test neither redraws the form nor drops the draft');
    // The unsaved draft still withholds the timer, as for any edit; the flag itself is gone.
    await page.locator('.helper-gallery-admin-form .helper-gallery-admin-status').getByText('需测试', { exact: true }).waitFor({ state: 'hidden' });
    await row(1).getByText('需测试', { exact: true }).waitFor({ state: 'hidden' });
    assert.equal(testPosts(), posts + 1, 'reading the result never repeats the request');
    assert.equal(await page.evaluate(() => window.VIEW_REFRESHES || 0), viewRefreshes, 'a test adds nothing to the gallery');
    await capture(page, 'test-passed.png');
    await closeTest(); await close(); await edit(1);
    assert.equal(await scheduleSwitch.isDisabled(), false, 'the passed setup may switch its timer on');
    assert.equal(await runButton(1).isDisabled(), false);
    await close();
    // A row tests the saved setup. A failed reply shows the diagnosis and the levels the gateway
    // named, and leaves the saved level and the flag untouched.
    testOutcome = 'fail'; testHolds = 0; posts = testPosts();
    await row(51).getByRole('button', { name: '测试生成', exact: true }).click(); await testDialog.waitFor();
    assert.match(await testDialog.innerText(), /模型\s+new-group-model[\s\S]*API Key\s+New group key[\s\S]*思考强度\s+medium[\s\S]*最大输出 Token\s+由网关决定（不传参数）/);
    await startTest().click();
    await testDialog.getByText('生成失败', { exact: true }).waitFor({ timeout: 8000 });
    assert.equal(testBodies().at(-1).max_output_tokens, null, 'a row tests the setup as saved: a setup without a budget is tested without the parameter');
    assert.match(await testDialog.innerText(), /HTTP 503[\s\S]*type=server_error[\s\S]*code=busy[\s\S]*request_id=req-test-1[\s\S]*模型服务暂不可用[\s\S]*诊断：http=503/);
    assert.match(await testDialog.innerText(), /本次请求为 medium；该次网关列出的档位：low、high、max。可手动选择后再试，不会自动重试。/);
    assert.equal(await testDialog.locator('iframe').count(), 0);
    assert.match(await row(51).innerText(), /需测试/); assert.equal(configs.get(51).reasoning_effort, 'medium', 'a failure does not change the saved level');
    await testDialog.getByRole('button', { name: '复制诊断', exact: true }).click();
    assert.match(await page.evaluate(() => window.COPIED), /^测试生成 · 模型 new-group-model · 思考强度 medium\n结果：失败 · HTTP 503 · type=server_error · code=busy · request_id=req-test-1/);
    assert.equal(testPosts(), posts + 1);
    await closeTest();
    // A successful reply that is not a displayable work is shown as such and does not pass.
    testOutcome = 'text'; posts = testPosts();
    await row(51).getByRole('button', { name: '测试生成', exact: true }).click(); await testDialog.waitFor();
    await startTest().click();
    await testDialog.getByText('未通过作品测试', { exact: true }).waitFor({ timeout: 8000 });
    assert.equal(await testDialog.getByText('生成成功', { exact: true }).count(), 1); assert.equal(await testDialog.getByText('测试通过', { exact: true }).count(), 0);
    assert.equal(await testDialog.locator('pre.helper-gallery-text-artwork').innerText(), 'plain text');
    assert.match(await row(51).innerText(), /需测试/);
    await closeTest();
    // A lost status read is repeated; the paid request is not.
    testOutcome = 'pass'; failTestReads = 2; posts = testPosts();
    await row(51).getByRole('button', { name: '测试生成', exact: true }).click(); await testDialog.waitFor();
    await startTest().click();
    await testDialog.getByText(/^状态读取失败，正在重试：状态暂不可用/).waitFor({ timeout: 8000 });
    await testDialog.getByText('测试通过', { exact: true }).waitFor({ timeout: 8000 });
    assert.equal(testPosts(), posts + 1); assert.doesNotMatch(await row(51).innerText(), /需测试/);
    await closeTest();
    // A refused request is not retried behind the administrator's back; it may be started again.
    rejectTest = '已有生成任务，请等待结束后再测试'; posts = testPosts();
    await row(51).getByRole('button', { name: '测试生成', exact: true }).click(); await testDialog.waitFor();
    await startTest().click();
    await testDialog.getByText('已有生成任务，请等待结束后再测试', { exact: true }).waitFor();
    assert.equal(testPosts(), posts + 1); assert.equal(await startTest().isEnabled(), true); rejectTest = null;
    await closeTest();
    // The management preview's work modal offers the same dialog for the configuration as saved now.
    // Clicking the row work action focuses config #1 in the existing viewer without recreating it.
    await gotoSection('configs');
    await more(1); await row(1).getByRole('button', { name: /^查看配置 / }).click();
    await page.waitForFunction(() => !!window.VIEW_OPTIONS && window.VIEW_SOURCE === 1 && window.VIEW_CREATES === 1);
    await page.evaluate(() => { const node = document.createElement('div'); node.id = 'real-feed'; document.body.append(node); window.realFeed = window.realHelperGallery(node, window.VIEW_OPTIONS); });
    const realFeed = page.locator('#real-feed');
    await realFeed.getByRole('button', { name: '查看作品：最近作品', exact: true }).click();
    const workModal = page.getByRole('dialog', { name: '作品详情', exact: true });
    await workModal.getByText('生成提示词', { exact: true }).waitFor();
    assert.match(await workModal.locator('.helper-gallery-detail-meta').innerText(), /new-model · 思考强度：xhigh/, 'a work shows the level it was sent with');
    const workTest = workModal.getByRole('button', { name: '测试生成', exact: true });
    assert.equal(await workTest.getAttribute('title'), '按该配置当前保存的设置测试生成一次，不复现这件历史作品');
    await workTest.click(); await testDialog.waitFor();
    assert.match(await testDialog.innerText(), /模型\s+new-model[\s\S]*思考强度\s+xhigh[\s\S]*最大输出 Token\s+8192 Token/, 'the modal tests the saved configuration, not the displayed work');
    await closeTest();
    await workModal.getByRole('button', { name: '关闭', exact: true }).click();
    // Exercise the same reader with portal revisions. An adapter ignoring abort must
    // not block fresh previews or paint an old response after a re-selection.
    await page.evaluate(() => {
      window.realFeed.destroy();
      const item = config_id => {
        const work = { config_id, group_id: 3, id: config_id + 10, title: `作品 ${config_id}`, model: 'same', status: 'success', kind: 'text', has_preview: config_id === 1 };
        return { config_id, group_id: 3, work };
      };
      window.roster = [1, 2];
      let revision = 0;
      window.realFeed = window.realHelperGallery(document.getElementById('real-feed'), { request(path) {
        if (path.startsWith('/gallery/feed?')) return { revision: String(++revision).repeat(64), items: window.roster.map(item) };
        if (path === '/gallery/previews') {
          const batch = preview => ({ items: [{ ...item(1).work, preview }], deferred: [] });
          if (window.releasePreview) return batch('重新勾选');
          return new Promise(resolve => { window.releasePreview = () => resolve(batch('迟到预览')); });
        }
        if (path === '/gallery/configs/1/works/11') return new Promise(resolve => {
          window.releaseWork = () => resolve({ ...item(1).work, content: '迟到详情' });
        });
        throw new Error('Unexpected gallery read');
      } });
    });
    const leaving = realFeed.locator('[data-config-id="1"]');
    await leaving.scrollIntoViewIfNeeded(); await page.waitForFunction(() => !!window.releasePreview);
    await leaving.getByRole('button').click(); await workModal.waitFor();
    await page.evaluate(() => { window.roster = [2]; return window.realFeed.refresh(); });
    assert.equal(await workModal.count(), 0); assert.equal(await leaving.count(), 0);
    assert.equal(await realFeed.locator('[data-config-id="2"]').count(), 1);
    await page.evaluate(() => { window.roster = [1, 2]; return window.realFeed.refresh(); });
    await leaving.scrollIntoViewIfNeeded(); await leaving.getByText('重新勾选').waitFor({ timeout: 3000 });
    await page.evaluate(() => { window.releasePreview(); window.releaseWork(); });
    assert.doesNotMatch(await realFeed.innerText(), /迟到预览/); assert.equal(await workModal.count(), 0);
    await page.evaluate(() => { window.realFeed.destroy(); document.getElementById('real-feed').remove(); });
    // ---- Maximum output tokens ---------------------------------------------
    // The budget is part of the setup a request sends. A test and a save of one form read the same
    // field, so they send the same budget, and the pass mark, which the server keys by the whole
    // setup, then covers what is saved. A setup saved before the field existed reports the budget it
    // runs with; an empty field is sent as null, never as that budget.
    const saves = () => writes.filter(value => value.path === '/_helper/api/admin/gallery/configs/1' && value.method === 'PUT').map(value => value.body);
    const saveForm = () => page.getByRole('button', { name: '保存配置', exact: true }).click();
    await gotoSection('configs'); requireTestOnChange = true; configs.get(1).test_required = true;
    await refresh();
    await row(1).getByText('需测试', { exact: true }).waitFor();
    await edit(1);
    assert.equal(await budgetControl.inputValue(), '8192', 'a setup saved before the field existed shows the budget it runs with');
    assert.equal(await budgetControl.getAttribute('placeholder'), '由网关决定（不传参数）');
    assert.match(await page.locator('.helper-gallery-admin-form').innerText(), /上限较高可能多花额度，网关或模型也可能限制得更低/);
    // Out of range or not an integer: it can be neither tested nor saved, and nothing is sent. The
    // test button is no form submission, so no browser validation runs for it.
    const sent = writes.length;
    for (const value of ['0', '393217', '1.5']) {
      await budgetControl.fill(value);
      assert.equal(await budgetControl.evaluate(node => node.checkValidity()), false, `${value} is not a valid budget`);
      assert.equal(await formTest().isDisabled(), true, `${value} withholds the test`);
    }
    await page.getByText('生成超时或最大输出 Token 无效：修正或清空后才能测试或保存。', { exact: true }).waitFor();
    await saveForm();
    assert.equal(writes.length, sent, 'an invalid budget is not saved');
    for (const value of ['1', '393216']) {
      await budgetControl.fill(value);
      assert.equal(await budgetControl.evaluate(node => node.checkValidity()), true, `${value} is a valid budget`);
      assert.equal(await formTest().isDisabled(), false, `${value} may be tested`);
    }
    // An unfinished entry reads as an empty value too. It is not a clearing, so it is never sent as null.
    // It is typed as an administrator would: a tool that fills fields refuses such a value.
    await budgetControl.focus(); await page.keyboard.press('Control+A'); await page.keyboard.type('-');
    assert.equal(await budgetControl.inputValue(), ''); assert.equal(await budgetControl.evaluate(node => node.validity.badInput), true);
    assert.equal(await formTest().isDisabled(), true, 'an unfinished entry is not taken for a cleared budget');
    await saveForm();
    assert.equal(writes.length, sent, 'an unfinished entry is not saved');
    // Tested from the draft, then saved from the same form: one integer, sent twice. The pass earned
    // by the draft covers the setup that is then saved, and nothing else before that.
    await budgetControl.fill('65536');
    await formTest().click(); await testDialog.waitFor();
    assert.match(await testDialog.innerText(), /思考强度\s+xhigh[\s\S]*最大输出 Token\s+65536 Token/);
    // The dialog is in the top layer, so only the viewport shows it.
    await page.screenshot({ path: path.join(screenshots, 'output-budget-test-dialog.png') });
    acceptDialog = false; const started = testBodies().length;
    await startTest().click();
    assert.match(lastDialog, /调用模型 new-model（Key：Primary team key，思考强度 xhigh，最大输出 Token 65536）[\s\S]*实际消耗该分组 Key 的额度/);
    assert.equal(testBodies().length, started, 'a cancelled confirmation sends nothing'); acceptDialog = true;
    await startTest().click();
    await testDialog.getByText('测试通过', { exact: true }).waitFor({ timeout: 8000 });
    assert.match(await row(1).innerText(), /需测试/, 'the pass belongs to the draft, not to the setup still saved with its old budget');
    await closeTest();
    await saveForm(); await page.getByText('配置已保存。', { exact: true }).waitFor();
    const tested = testBodies().at(-1), saved = saves().at(-1);
    assert.deepEqual(tested, { group_id: 1, model: 'new-model', key_id: 10, api_format: 'responses', reasoning_effort: 'xhigh', timeout_seconds: null, max_output_tokens: 65536 });
    assert.deepEqual(saved, { name: malicious, model: 'new-model', key_id: 10, api_format: 'responses', reasoning_effort: 'xhigh', interval_minutes: 45, timeout_seconds: null, max_output_tokens: 65536, enabled: false });
    // ``group_id`` names the configuration under ``/configs/1``; everything else is the call's setup.
    const call = Object.fromEntries(Object.entries(tested).filter(([key]) => key !== 'group_id'));
    assert.deepEqual(Object.fromEntries(Object.keys(call).map(key => [key, saved[key]])), call, 'the save sends exactly the setup that was tested, the budget included');
    assert.equal(configs.get(1).max_output_tokens, 65536);
    await row(1).getByText('需测试', { exact: true }).waitFor({ state: 'hidden' });
    // Switching the timer on re-sends the saved setup as it is, the budget included.
    await edit(1); assert.equal(await budgetControl.inputValue(), '65536');
    assert.equal(await scheduleSwitch.isDisabled(), false, 'the saved setup is the one that passed');
    await capture(page, 'output-budget-set.png');
    await scheduleSwitch.check(); await page.getByText('自动生成已开启。', { exact: true }).waitFor();
    assert.equal(saves().at(-1).max_output_tokens, 65536, 'enabling re-sends the saved budget'); assert.equal(configs.get(1).max_output_tokens, 65536);
    await scheduleSwitch.uncheck(); await page.getByText('自动生成已暂停。', { exact: true }).waitFor();
    // A changed budget is a changed setup. Like the real API, the server asks for a test again: a
    // pass earned with another budget does not count, and the timer stays withheld until one does.
    // A cleared field is such a change too; it is sent as null, and the gateway then decides.
    for (const [typed, shown, budget, said] of [['4096', '4096', 4096, '4096'], ['', '', null, '由网关决定']]) {
      await edit(1); await budgetControl.fill(typed); await saveForm(); await page.getByText('配置已保存。', { exact: true }).waitFor();
      assert.equal(saves().at(-1).max_output_tokens, budget, 'the form saves the budget it shows, a cleared one as null');
      assert.equal(configs.get(1).max_output_tokens, budget);
      await row(1).getByText('需测试', { exact: true }).waitFor();
      await edit(1);
      assert.equal(await budgetControl.inputValue(), shown, 'the saved budget is shown again; a cleared one is not the budget it replaced');
      assert.equal(await scheduleSwitch.isDisabled(), true, 'a changed budget withholds the timer until a test of its own passes');
      await formTest().click(); await testDialog.waitFor();
      assert.match(await testDialog.innerText(), new RegExp(`最大输出 Token\\s+${shown || '由网关决定（不传参数）'}`));
      await startTest().click();
      assert.match(lastDialog, new RegExp(`思考强度 xhigh，最大输出 Token ${said}）`));
      await testDialog.getByText('测试通过', { exact: true }).waitFor({ timeout: 8000 });
      assert.equal(testBodies().at(-1).max_output_tokens, budget, 'the test sends the same budget as the save');
      await closeTest();
      await row(1).getByText('需测试', { exact: true }).waitFor({ state: 'hidden' });
      assert.equal(await scheduleSwitch.isDisabled(), false, 'the tested budget may run on the timer again');
    }
    // A saved setup whose budget this page may not send is not tested without it. The paid request
    // waits for a fresh read or a correction instead of running with the limit silently dropped.
    await close(); configs.get(1).max_output_tokens = 500000;
    await refresh();
    let withheld = testBodies().length;
    await row(1).getByRole('button', { name: '测试生成', exact: true }).click(); await testDialog.waitFor();
    assert.match(await testDialog.innerText(), /最大输出 Token\s+无法确认/);
    await testDialog.getByText('无法确认该配置的最大输出 Token。请重新打开智商检测后再测试；仍未解决时，请在编辑中填写 1～393216 的整数或留空后保存。', { exact: true }).waitFor();
    assert.equal(await startTest().isDisabled(), true, 'a budget that cannot be sent withholds the paid request');
    await startTest().evaluate(node => node.click());
    assert.equal(testBodies().length, withheld, 'nothing is sent for a setup whose budget cannot be sent as saved');
    await closeTest();
    // The form shows the value as reported and refuses it the same way until it is corrected or cleared.
    await edit(1); withheld = saves().length;
    assert.equal(await budgetControl.inputValue(), '500000'); assert.equal(await formTest().isDisabled(), true, 'the form does not test it either');
    await saveForm(); assert.equal(saves().length, withheld, 'nor is it saved');
    await close();
    // A response that states no budget at all is not read as a cleared one either.
    delete configs.get(1).max_output_tokens;
    await refresh();
    withheld = testBodies().length;
    await row(1).getByRole('button', { name: '测试生成', exact: true }).click(); await testDialog.waitFor();
    assert.match(await testDialog.innerText(), /最大输出 Token\s+无法确认/); assert.equal(await startTest().isDisabled(), true, 'a missing budget is not a cleared one');
    await startTest().evaluate(node => node.click()); await closeTest();
    assert.equal(testBodies().length, withheld, 'nothing is sent for a setup whose budget was not reported');
    // In the editor it is not read as a cleared one either. Untouched, the field sends nothing, so
    // saving another change keeps the stored budget, and a test waits; what the administrator then
    // types, or clears, is sent as exactly that.
    await edit(1);
    assert.equal(await budgetControl.inputValue(), ''); assert.equal(await budgetControl.getAttribute('placeholder'), '未能读取，保存时保持不变');
    assert.equal(await formTest().isDisabled(), true, 'a budget that was not reported is not tested as if cleared');
    await page.locator('[name=gallery_name]').fill('只改名称'); assert.equal(await formTest().isDisabled(), true, 'nor after another field is edited');
    await page.getByText('未能读到该配置的最大输出 Token：保存时保持原值不变，填写或清空后才能测试。', { exact: true }).waitFor();
    await saveForm(); await page.getByText('配置已保存。', { exact: true }).waitFor();
    assert.equal(saves().at(-1).name, '只改名称');
    assert.equal('max_output_tokens' in saves().at(-1), false, 'an untouched budget that was not reported is left out of the save');
    assert.equal('max_output_tokens' in configs.get(1), false, 'the stored budget is kept'); configs.get(1).name = malicious;
    await edit(1); await budgetControl.fill('2048');
    assert.equal(await budgetControl.getAttribute('placeholder'), '由网关决定（不传参数）'); assert.equal(await formTest().isDisabled(), false, 'a typed budget may be tested');
    await saveForm(); await page.getByText('配置已保存。', { exact: true }).waitFor();
    assert.equal(saves().at(-1).max_output_tokens, 2048, 'a budget the administrator types is sent'); assert.equal(configs.get(1).max_output_tokens, 2048);
    delete configs.get(1).max_output_tokens;
    await refresh();
    await edit(1); await budgetControl.fill('8'); await budgetControl.fill(''); await saveForm(); await page.getByText('配置已保存。', { exact: true }).waitFor();
    assert.equal(saves().at(-1).max_output_tokens, null, 'a budget the administrator clears is sent as null'); assert.equal(configs.get(1).max_output_tokens, null);
    // Saved without a budget, as a new setup is: the row tests it exactly so, without the parameter.
    configs.get(1).max_output_tokens = null;
    await refresh();
    await row(1).getByRole('button', { name: '测试生成', exact: true }).click(); await testDialog.waitFor();
    assert.match(await testDialog.innerText(), /最大输出 Token\s+由网关决定（不传参数）/); assert.equal(await startTest().isDisabled(), false);
    await startTest().click();
    await testDialog.getByText('测试通过', { exact: true }).waitFor({ timeout: 8000 });
    assert.equal(testBodies().at(-1).max_output_tokens, null, 'a row tests a setup saved without a budget by sending null');
    await closeTest();
    requireTestOnChange = false;
    assert.equal(rejectedBudgets, 0, 'the page never sends a budget the API would refuse');
    await edit(1); await capture(page, 'output-budget-cleared.png'); await close();
    // ---- Untested comparison members ---------------------------------------
    // A saved member that still needs a test is kept: it can be unchecked and saved, while the
    // round and the timer wait. A setup needing a test cannot be checked in the first place.
    comparisonConfig = { config_ids: [1, 63, 64], prompt: commonPrompt, interval_minutes: 30, enabled: false, next_at: null, running: false };
    configs.get(1).test_required = true; configs.get(63).test_required = true; configs.get(65).test_required = true;
    await refresh();
    await gotoSection('comparison'); await sharedPanel.locator('.helper-gallery-admin-status').getByText('需测试', { exact: true }).waitFor();
    assert.match(await comparisonSummary.innerText(), /3 个参与配置 · 定时已暂停 · 需测试$/);
    assert.match(await sharedForm.innerText(), /配置 #1、#63 的当前设置尚未通过测试生成，本轮不会生成，也不会开启定时。请先为其「测试生成」，或将其移出参测配置。/);
    assert.equal(await sharedRun.isDisabled(), true); assert.equal(await page.locator('[name=gallery_comparison_enabled]').isDisabled(), true);
    assert.equal(await participant(1).isDisabled(), false, 'an existing untested member can be unchecked'); assert.equal(await participant(1).isChecked(), true);
    assert.equal(await participant(65).isDisabled(), true, 'an untested setup cannot be newly checked');
    assert.equal(await row(63).locator('[data-test-config]').isDisabled(), false, 'a member can be tested where it stands');
    await sharedPanel.getByText('参测配置的当前设置尚未通过测试生成，本轮不会按定时生成；请先为其测试，或将其移出参测配置。', { exact: true }).waitFor();
    // Checked while it was tested, then marked untested: saving is withheld until it is unchecked.
    await participant(61).check();
    configs.get(61).test_required = true;
    await refresh();
    await page.locator('label.check-chip').filter({ has: page.locator('[name=gallery_comparison_config_ids][value="61"]') }).getByText(/#61（需测试）$/).waitFor();
    assert.equal(await saveShared.isDisabled(), true, 'an untested setup cannot be saved into the comparison');
    assert.match(await sharedForm.innerText(), /配置 #61 尚未通过测试生成，不能新加入同题对比：请先为其「测试生成」，或取消勾选。/);
    await participant(61).uncheck();
    assert.equal(await saveShared.isDisabled(), false); assert.doesNotMatch(await sharedForm.innerText(), /不能新加入同题对比/);
    await participant(1).uncheck(); await participant(63).uncheck(); await participant(62).check(); await saveShared.click();
    await sharedPanel.getByText('同题设置已保存。', { exact: true }).waitFor();
    assert.deepEqual(comparisonConfig.config_ids, [62, 64]); assert.equal(await sharedRun.isDisabled(), false, 'a comparison without untested members runs again');
    assert.doesNotMatch(await comparisonSummary.innerText(), /需测试/);
    // A test started elsewhere holds the slot too: the page follows the server's answer.
    remoteTesting = true; await refresh();
    await page.waitForFunction(() => document.querySelector('[data-gallery-config-id="65"] [data-test-config]')?.disabled === true);
    assert.equal(await runButton(65).isDisabled(), true, 'a test elsewhere withholds manual generation');
    remoteTesting = false;
    await page.waitForFunction(() => { const button = document.querySelector('[data-gallery-config-id="65"] [data-test-config]'); return button && !button.disabled; }, null, { timeout: 10000 });
    assert.equal(await runButton(65).isDisabled(), false, 'the slot is released without a manual refresh');
    // A clean demonstration of the actual table, using synthetic rows rather than the deliberately
    // malformed and conflicting fixtures used for the assertions above.
    configs.clear(); comparisonRound = null;
    comparisonConfig = { config_ids: [201, 205], prompt: commonPrompt, interval_minutes: 30, enabled: false, running: false };
    for (const [index, [model, name, group_id, api_format, reasoning_effort, enabled]] of [
      ['atlas-code', '代码生成', 1, 'responses', 'high', false], ['nova-chat', '日常对话', 1, 'chat', 'default', true],
      ['atlas-code', '轻量推理', 1, 'responses', 'low', false], ['prism-art', '视觉创作', 3, 'chat', 'high', true],
      ['terra-pro', '综合能力', 3, 'responses', 'medium', false], ['orbit-mini', '快速响应', 3, 'chat', 'default', false],
    ].entries()) {
      const config_id = 201 + index;
      configs.set(config_id, { config_id, model, name, group_id, key_id: group_id * 10, api_format, reasoning_effort, enabled,
        interval_minutes: 30, max_output_tokens: null, test_required: config_id === 206, running: false });
    }
    // Return to the top before reloading so Chromium's scroll restoration does not
    // reopen the page at #gallery-comparison and pull #gallery-preview into view.
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.reload(); await row(206).waitFor();
    assert.equal(await rowCount(), 6); assert.equal(await selected(201).isChecked(), true);
    assert.equal(await page.evaluate(() => window.VIEW_CREATED), undefined, 'preview stays idle after reload until scrolled or clicked');
    await capture(page, 'config-table.png');
    await page.setViewportSize({ width: 320, height: 720 });
    await page.evaluate(() => document.documentElement.classList.add('dark'));
    await page.waitForTimeout(350); // Let the upstream color transitions finish before capture.
    assert.equal(await page.locator('.helper-subnav, [data-gallery-tab]').count(), 0, 'no internal secondary tabs on mobile');
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, 'flattened page fits 320px');
    await gotoSection('configs');
    await page.screenshot({ path: path.join(screenshots, 'config-table-320-dark.png') });
    await page.setViewportSize({ width: 1440, height: 1100 }); await page.evaluate(() => document.documentElement.classList.remove('dark'));
    assert.equal(await page.evaluate(() => window.VIEW_CREATED), undefined, 'preview stays idle at top before row work action');
    await more(201); await row(201).getByRole('button', { name: /^查看配置 / }).click();
    await page.waitForFunction(() => window.VIEW_CREATED === true && window.VIEW_CREATES === 1 && window.VIEW_SOURCE === 201);
    assert.equal(await inViewport(section('preview')), true, 'clicking row work from a fresh page initializes and scrolls to preview');
    await gotoSection('configs'); await more(205); await row(205).getByRole('button', { name: /^查看配置 / }).click();
    await page.waitForFunction(() => window.VIEW_CREATES === 1 && window.VIEW_SOURCE === 205);
    configs.clear(); keys=[]; comparisonConfig=null; await page.reload(); await page.getByText('还没有配置模型分组',{exact:true}).waitFor(); await page.getByText('已读取 4 个上游分组，尚无可用的分组 API Key。',{exact:false}).waitFor(); assert.equal(await page.getByRole('button',{name:'新增配置',exact:true}).isEnabled(),true); await capture(page, 'empty-no-key.png');
    keyError='可用 Key 查询失败'; await refresh(); await page.getByText('API Key 目录暂不可用，请刷新后确认可用的分组 Key。',{exact:true}).waitFor();
    assert.equal(await page.evaluate(()=>localStorage.length+sessionStorage.length),0); await gotoSection('preview'); await page.waitForFunction(()=>window.VIEW_CREATED===true);
    const logsBeforeDestroy = logRequests.length;
    await page.evaluate(()=>document.getElementById('admin').remove()); await page.waitForFunction(()=>window.VIEW_DESTROYED===true);
    await page.evaluate(() => { window.dispatchEvent(new Event('resize')); window.dispatchEvent(new Event('scroll')); });
    assert.equal(logRequests.length, logsBeforeDestroy, 'destroyed view starts no further log reads');
    assert.deepEqual(errors,[]);
    console.log(JSON.stringify({passed:true,screenshots,checks:['official group platform SVG and badges, display and Key aliases, missing directory fallback','flattened four-section vertical layout with aligned widths and no secondary tabs','centered comparison timer and wrapping phone caption','filters, pagination and cross-page draft keyed by config ID','dirty editor and comparison navigation guard','cancelled requests, stale schedule protection and inline rollback','320px stacked cards and menu fit, preview and observers are disposed on exit','persisted list without automatic form/grid','same-group add/edit/select by config ID and Key ownership', 'single run and in-flight guard', 'cancel, conflict and confirmed config deletion','scheduled run noticed on editor open releases the run buttons','opened round list survives run polling','stale poll read dropped after a pause','failed pause keeps polling the active run','Key names, reasoning strength and per-group timeout safe payload','native switch geometry','revoked-key and options-failure pause','official no-Key groups remain visible','new saves and failed edits retained','shared membership links and operations','stale stop never targets a newer round','stop read-back recovery, preserved work and editing participants/prompt','refresh retains draft and jobs','catalog failure and retry','meaningful empty state','mobile/dark and lazy-view cleanup','retired none level is neither offered nor submitted','converted legacy none equal to a sibling is kept, named and never run','round holding a blocked config is refused until the participants change','history keeps the level a past run was sent with','model picker lists what the Key really offers and keeps unlisted names as explicit custom values','late model list for a Key left meanwhile is dropped; a name typed meanwhile is kept','listed levels are marked in place and never move the saved level','an untested setup cannot switch its timer on or newly join a comparison, but runs by hand','cancelled confirmation sends nothing and a double click sends one paid request','test reply is rendered in a sandbox frame and never published as a work','failed and non-displayable replies are shown as such and do not pass','a lost status read is retried without repeating the request','an existing untested member can be unchecked and saved','a test elsewhere withholds generation until the server releases the slot','a migrated setup shows the budget it runs with and a new one leaves it to the gateway','an invalid or unfinished budget can be neither tested nor saved','a draft test and the save of the same form send the same budget; a cleared field is sent as null','enabling, editing another field and a shared participant keep the saved budget','a changed budget needs a passing test of its own before the timer switches on','a saved budget that cannot be sent as reported withholds the test instead of being dropped','a saved budget a response did not state is kept by an untouched save and sent only once typed or cleared']},null,2));
  } finally { await browser.close(); await new Promise(resolve=>server.close(resolve)); }
})().catch(error=>{console.error(error);process.exitCode=1});
