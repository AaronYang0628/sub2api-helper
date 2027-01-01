/* GitHub Pages adapter: every API operation is simulated in memory.
 * No backend, SMTP, model call, credential exchange or persistent user data. demo-site.js draws a
 * stand-in for the sub2api pages; this file keeps their example rows, the group guides and the example
 * gallery, and answers, in place of the Helper's API, the requests that its own production scripts
 * (native.js, key-guide-ui.js, feature.js, gallery-view.js) send. The pages' CSP has connect-src
 * 'none', so nothing can leave the browser anyway. */
'use strict';
(() => {
  // Assets sit in <site>/assets: this script's own address names the site root, also under /<repository>/.
  const assetRoot = new URL('../', document.currentScript.src);
  const base = assetRoot.pathname;
  const bodyClass = document.body.classList;
  const galleryDemo = bodyClass.contains('demo-gallery');
  const resultDemo = bodyClass.contains('demo-benchmark');
  const benchmarkPng = 'data:image/png;base64,' +
    'iVBORw0KGgoAAAANSUhEUgAAAPAAAABgCAYAAAAjM//RAAAB6ElEQVR4nO3TsW0VURBAUTeASFwfJRBSAwU4oQFqoAhCSiBy' +
    'BAkBCEE6AUIY/X3Pd/cEJx2NRnPvvvz8/gtoutu9APD/BAxhAoYwAUOYgCFMwBAmYAgTMIQJGMIEDGEChjABQ5iAIUzAECZg' +
    'CBMwhAkYwm4W8McfX4F/JGAIEzCECRjCBAxhAj7I/Yf3T7J7X5oEfBABs4KADyJgVhDwQQTMCgI+iIBZQcAHETArCHh48fD2' +
    'Sf42S8CsIOBBwNQIeDhTwC/fvCZEwAIWcJiABSzgMAELWMBhAhawgMMuG/AtDyVgBCxgAXPTvxTwBQPmGgQ8CJgaAQ8CpkbA' +
    'g4CpEfAgYGoEPAiYGgEPAqZGwIOAqRHwIGBqBDycKeBXj584wO5gBSxgBCxgAV/T7mAFLGAELGABX9PuYAUsYAQs4OceMNcg' +
    '4EHA1Ah4EDA1Ah4ETI2ABwFTI+BBwNQIeBAwNQIeBEyNgIczBfzu2+dL2h2UgAUsYAFfJ2D+bHdIAl5DwCe1OyQBryHgk9od' +
    'koDXEDCECRjCBAxhAoYwAUOYgCFMwBAmYAgTMIQJGMIEDGEChrBnFzCwnoAhTMAQJmAIEzCECRjCBAxhAoYwAUOYgCFMwBAm' +
    'YAgTMIQJGMIEDGEChjABQ5iAIew3C7pDy/nEBHwAAAAASUVORK5CYII=';
  const benchmarkGif = 'data:image/gif;base64,' +
    'R0lGODlhQAAYAIEAAPD9+g2UiJn25A92biH/C05FVFNDQVBFMi4wAwEAAAAh+QQAKAAAACwAAAAAQAAYAAAC/wRBEARBEARB' +
    'EARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARB' +
    'EARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARB' +
    'EARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARB' +
    'EARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEP8EQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAE' +
    'QRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAE' +
    'QRAEQRAEQRAEQRAEQRAEQRAEQRAEwTAMwzAMwzAMwzAMQ1EURVEURVEURVEURVEURVEURVEURVEURVEURRAEQRAEQRAEwTAM' +
    'wzAMwzAMwzAMQ1EURVEURVEURVEURVEURVEURVEURVEURVEURRAEQRAEQRAEwTAMwzAMwzAMwzAMQ1EURVEURVEURVEURVH/' +
    'FEVRFEVRFEVRFEVRFEUQBEEQBEEQBMEwDMMwDMMwDMMwDENRFEVRFEVRFEVRFEVRFEVRFEVRFEVRFEVRFEUQBEEQBEEQBMEw' +
    'DMMwDMMwDMMwDENRFEVRFEVRFEVRFEVRFEVRFEVRFEVRFEVRFEUQBEEQBEEQBMEwDMMwDMMwDMMwDENRFEVRFEVRFEVRFEVR' +
    'FEVRFEVRFEVRFEVRFEUQBEEQBEEQBMEwDMMwDMMwDMMwDENRFEVRFEVRFEVRFEVRFEVRFEVRFEVRFEVRFEUQBEEQBEEQBMEw' +
    'DMMwDMMwDMMwDENRFEVRFEVRFEVRFEVRFEVRFEVRFEVRFEVRFEUQ/wRBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARB' +
    'EARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARB' +
    'EARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARB' +
    'EARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARB' +
    'EARBEARBEIUEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAE' +
    'QRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAEQRAFACH5' +
    'BAAoAAAALAAAAABAABgAAAL/BEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQ' +
    'BEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQ' +
    'BEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQ' +
    'BEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQ/wRBEARBEARBEARBEARB' +
    'EARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARB' +
    'EARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEATBMAzDMAzDMAzDMAzDMAzDMAzDMAzDMAzD' +
    'MAzDMAzDMAzDMAzDMAxDEARBEARBEATBMAzDMAzDMAzDMAzDMAzDMAzDMAzDMAzDMAzDMAzDMAzDMAzDMAxDEARBEARBEATB' +
    'MAzDMAzDMAzDMAzDMAzDMAzDMAzDMAzDMP8MwzAMwzAMwzAMwzAMQxAEQRAEQRAEwTAMwzAMwzAMwzAMwzAMwzAMwzAMwzAM' +
    'wzAMwzAMwzAMwzAMwzAMQxAEQRAEQRAEwTAMwzAMwzAMwzAMwzAMwzAMwzAMwzAMwzAMwzAMwzAMwzAMwzAMQxAEQRAEQRAE' +
    'wTAMwzAMwzAMwzAMwzAMwzAMwzAMwzAMwzAMwzAMwzAMwzAMwzAMQxAEQRAEQRAEwTAMwzAMwzAMwzAMwzAMwzAMwzAMwzAM' +
    'wzAMwzAMwzAMwzAMwzAMQxAEQRAEQRAEwTAMwzAMwzAMwzAMwzAMwzAMwzAMwzAMwzAMwzAMwzAMwzAMwzAMQxD/BEEQBEEQ' +
    'BEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQ' +
    'BEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQ' +
    'BEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQ' +
    'BEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQBEEQhQRBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARB' +
    'EARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARBEARB' +
    'EARBEARBEARBEARBEARBEARBEARBEAUAOw==';
  const benchmarkMedia = { png: benchmarkPng, gif: benchmarkGif };
  const SITE = 'https://sub2api.example.invalid'; // the example site's public API address; .invalid never resolves
  let sequence = 20; // IDs of the schedules saved from an account row
  const clone = value => JSON.parse(JSON.stringify(value));
  const created = '2026-08-01T09:00:00+08:00';
  // type: the site offers its own "sync" button after the name of an API-key account only.
  const accounts = [
    { id: 1, name: '夜间免费额度 · OpenAI A', platform: 'openai', type: 'apikey', status: 'active', schedulable: true, group_ids: [1] },
    { id: 2, name: '夜间免费额度 · OpenAI B', platform: 'openai', type: 'apikey', status: 'active', schedulable: true, group_ids: [1] },
    { id: 3, name: 'Claude 日常账号', platform: 'anthropic', type: 'oauth', status: 'active', schedulable: true, group_ids: [2] },
    { id: 4, name: 'Gemini 备用账号', platform: 'gemini', type: 'oauth', status: 'active', schedulable: false, group_ids: [2, 5] },
    { id: 5, name: '测试账号 · 可手动切换', platform: 'openai', type: 'apikey', status: 'active', schedulable: false, group_ids: [3] },
    { id: 6, name: 'Codex 团队账号', platform: 'openai', type: 'apikey', status: 'active', schedulable: true, group_ids: [3] },
  ];
  // Static examples only. Even an explicit test click cannot create resources or call a model.
  const usagePause = { reason: '账号用量已达到原站 95% 自动停调阈值（5 小时窗口）', until: new Date(Date.now() + 3600000).toISOString() };
  function dispatchBlock(account) {
    if (account?.schedulable === false) return { reason: '账号未开启调度', until: null };
    if (account?.id === 1 && Date.now() < Date.parse(usagePause.until)) return usagePause;
  }
  const defaultPolicy = { strategy: 'pessimistic', threshold: 95, streak: 0, next_at: null };
  const sampleJob = { ...defaultPolicy, enabled: true, isolated: false, running: false, stop_unconfirmed: false,
    model: 'gpt-6.3-astra', method: 'text', api: 'responses', interval_minutes: 60,
    resource: { ready: true, group_name: '示例验证组', key_name: '指纹验证示例' } };
  const fingerprintJobs = new Map([
    [1, { ...sampleJob, last: { at: '2026-12-05T02:00:00Z', status: 'error', manual: true, model: sampleJob.model,
      method: 'text', api: 'responses', round: 1, elapsed_ms: 14500, message: '有效样本 2/3 · 第 3 条响应未完整结束' } }],
    [3, { ...sampleJob, model: 'claude-sonnet-5.6', api: 'message',
      strategy: 'optimistic', threshold: 90, streak: 1, next_at: new Date(Date.now() + 600000).toISOString(),
      last: { at: new Date().toISOString(), status: 'recheck', manual: false, model: 'claude-sonnet-5.6',
        method: 'text', api: 'message', strategy: 'optimistic', threshold: 90, streak: 1,
        prediction: 'claude-sonnet-5.6', probability: 0.883, message: '置信度低于 90%' },
      resource: { ...sampleJob.resource, key_id: 103, group_id: 103, stage: 'ready' } }],
    [5, { ...sampleJob, last_skip: { at: '2026-12-05T03:00:00Z', message: '账号未开启调度，已跳过本次验证' } }],
  ]);
  // The visitor of the demo: the administrator, whose own keys the keys page lists.
  const ME = 105;
  // usage_today is the server-day total in the native users list, including subscriptions.
  // B: $0.35 wallet + $2.00 subscription; C: $0.40 subscription only.
  const users = [
    { id: 101, username: '示例用户 A', email: 'demo.a@example.invalid', role: 'user', status: 'active', balance: 52.4, usage_today: 1.12, last_used_at: '2026-11-16T21:05:00+08:00', created_at: created },
    { id: 102, username: '示例用户 B', email: 'demo.b@example.invalid', role: 'user', status: 'active', balance: 0.8, usage_today: 2.35, last_used_at: '2026-11-15T16:20:00+08:00', created_at: created },
    // 示例用户 C is marked by both: an idle reminder underneath and, over it, the balance rule —
    // clearing the balance mark on this row shows the mail colour return, exactly one half at a time.
    { id: 103, username: '示例用户 C', email: 'demo.c@example.invalid', role: 'user', status: 'active', balance: 0.3, usage_today: 0.4, last_used_at: '2026-10-01T13:00:00+08:00', created_at: created },
    { id: 104, username: '示例用户 D', email: 'demo.d@example.invalid', role: 'user', status: 'disabled', balance: 0, usage_today: 0, last_used_at: '2026-09-20T11:30:00+08:00', created_at: created },
    { id: 105, username: '示例管理员', email: 'admin@example.invalid', role: 'admin', status: 'active', balance: 128.5, usage_today: 0, last_used_at: null, created_at: created },
  ];
  // Rows of the simulated groups page. Only public groups billed by usage (standard) enter the price page.
  const groups = [
    { id: 1, name: '夜间免费分组', platform: 'openai', status: 'active', subscription_type: 'subscription', rate_multiplier: 1, monthly_limit_usd: 100, is_exclusive: false, active_account_count: 2, account_count: 2 },
    { id: 2, name: '高级订阅分组', platform: 'anthropic', status: 'active', subscription_type: 'subscription', rate_multiplier: 1.5, monthly_limit_usd: 200, is_exclusive: false, active_account_count: 1, account_count: 1 },
    { id: 3, name: '团队分组', platform: 'openai', status: 'active', subscription_type: 'standard', rate_multiplier: 1, is_exclusive: false, active_account_count: 2, account_count: 2 },
    { id: 4, name: 'Kimi 示例分组', platform: 'kimi', status: 'active', subscription_type: 'standard', rate_multiplier: 1, is_exclusive: true, active_account_count: 0, account_count: 0 },
    { id: 5, name: 'Gemini 按量分组', platform: 'gemini', status: 'active', subscription_type: 'standard', rate_multiplier: 0.8, is_exclusive: false, active_account_count: 1, account_count: 1 },
  ];
  // Rows of the simulated keys page, owned by the visitor (the administrator). Each has a value made for
  // this demo alone: syntactically valid for the auto-fill check, obviously not a credential of any site.
  // The official tutorial still shows YOUR_API_KEY; only the group's guide pane is filled with it.
  const demoKeyValue = id => `sk-demo_${String(id).padStart(4, '0')}-this-is-not-a-credential`;
  const keys = [
    { id: 1, name: 'Codex 桌面', user_id: ME, group_id: 1, status: 'active' },
    { id: 2, name: 'Claude Code', user_id: ME, group_id: 2, status: 'active' },
    { id: 3, name: '团队共用', user_id: ME, group_id: 3, status: 'active' },
    { id: 4, name: 'Kimi 试用', user_id: ME, group_id: 4, status: 'active' },
    { id: 5, name: '脚本自检', user_id: ME, group_id: null, status: 'active' },
  ];
  // Built-ins are ordinary site assets. Only the editor's own uploads need a memory store.
  const images = new Map();
  let imageSeq = 1;
  const imageId = n => n.toString(16).padStart(32, '0');
  const galleryStart = Date.now();
  let comparisonSequence = 9000;
  const sharedGalleryPrompt = '创作一幅白鹭与自行车经过河畔的原创场景。可用完整 HTML/CSS 或 SVG，体现白鹭、自行车、河岸与微风。只输出作品源码，不使用脚本、外部资源或字体。';
  // Original offline artwork, made only from HTML/CSS and vector primitives.
  function cyclingScene(variant = 0) {
    const skies = ['#dff5ee', '#f8e8d2', '#dfeafa'];
    return `<style>
      *{box-sizing:border-box}html,body{margin:0;width:100%;height:100%;overflow:hidden}body{font-family:system-ui,sans-serif;background:${skies[variant % 3]}}main{width:100%;height:100%;position:relative}svg{display:block;width:100%;height:100%;object-fit:cover}.caption{position:absolute;top:7%;left:6%;color:#164e47}.caption small{font-size:10px;letter-spacing:.18em}.caption h1{font-size:clamp(16px,4vw,32px);font-weight:600;margin:6px 0}.cloud{animation:drift 12s ease-in-out infinite alternate}.bird{animation:bob 3s ease-in-out infinite alternate;transform-origin:490px 260px}@keyframes drift{to{transform:translateX(26px)}}@keyframes bob{to{transform:translateY(-3px)}}@media(prefers-reduced-motion:reduce){.cloud,.bird{animation:none}}
      </style><main><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 720 420" role="img" aria-label="原创场景：白鹭与单车经过河畔">
      <rect width="720" height="420" fill="${skies[variant % 3]}"/><circle cx="591" cy="79" r="38" fill="#f8cf80"/><g class="cloud" fill="#fff" opacity=".75"><ellipse cx="390" cy="103" rx="49" ry="14"/><ellipse cx="365" cy="93" rx="21" ry="19"/><ellipse cx="397" cy="88" rx="27" ry="23"/></g>
      <path d="M0 244Q160 118 346 242T720 209V420H0Z" fill="#badfd1"/><path d="M0 301Q180 237 361 283T720 280V420H0Z" fill="#85bcb0"/><path d="M0 351Q270 287 720 340V420H0Z" fill="#d5a97c"/><path d="M0 374Q270 312 720 363" stroke="#f5e0b8" stroke-width="5" stroke-dasharray="23 17" fill="none"/>
      <g fill="none" stroke="#235f66" stroke-width="6" stroke-linecap="round" stroke-linejoin="round"><circle cx="255" cy="296" r="51"/><circle cx="413" cy="296" r="51"/><path d="M255 296L301 211 349 296H255L328 237H390L413 296M349 296L379 205H399M301 211L289 199H272"/><path d="M370 205H397" stroke-width="10"/></g><circle cx="349" cy="296" r="9" fill="#e7794c"/><path d="M349 296L371 308" stroke="#e7794c" stroke-width="5" stroke-linecap="round"/>
      <g class="bird"><ellipse cx="493" cy="260" rx="37" ry="25" fill="#fffdf5"/><path d="M515 251Q541 230 531 210Q524 187 538 177" fill="none" stroke="#fffdf5" stroke-width="19" stroke-linecap="round"/><circle cx="540" cy="174" r="14" fill="#fffdf5"/><path d="M552 173L577 179 552 184Z" fill="#e89f43"/><circle cx="544" cy="170" r="2.7" fill="#24464b"/><path d="M476 258Q489 242 506 262" fill="none" stroke="#dfebde" stroke-width="4"/><path d="M481 281L478 313M499 283L506 313M467 315H483M499 315H516" fill="none" stroke="#bc8343" stroke-width="4" stroke-linecap="round"/></g>
      <g stroke="#437d67" stroke-width="3" stroke-linecap="round"><path d="M101 332V279M101 303L84 288M101 315L119 297M629 327V284M629 309L612 296"/></g></svg><div class="caption"><small>ORIGINAL SCENE · HTML / CSS</small><h1>沿着风，慢慢骑。</h1></div></main>`;
  }
  function posterScene(variant = 0) {
    return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 720 540" role="img" aria-label="原创示例：白鹭与自行车的几何海报"><rect width="720" height="540" fill="${['#f5e8cb', '#f2dfd1', '#e5e7cc'][variant % 3]}"/><circle cx="528" cy="157" r="109" fill="#cc6849"/><path d="M0 368L224 225 402 368 720 281V540H0Z" fill="#90a995"/><path d="M0 439Q270 357 720 428V540H0Z" fill="#2e6669"/><g fill="none" stroke="#173c47" stroke-width="8" stroke-linejoin="round"><circle cx="247" cy="388" r="57"/><circle cx="430" cy="388" r="57"/><path d="M247 388L297 287 355 388H247L328 315H407L430 388M355 388L389 277H413M297 287L282 272H260"/></g><g fill="#fff9e8"><ellipse cx="490" cy="294" rx="43" ry="29"/><path d="M513 290Q554 260 539 224Q532 201 549 188L558 201Q548 215 558 235Q569 267 534 307Z"/><circle cx="552" cy="191" r="16"/></g><path d="M567 190L598 198 567 204Z" fill="#eab25c"/><circle cx="556" cy="186" r="3" fill="#173c47"/><path d="M473 319L467 353M497 321L505 353" stroke="#d1ad6d" stroke-width="5"/><g fill="#173c47" font-family="system-ui,sans-serif"><text x="40" y="52" font-size="12" letter-spacing="4">ORIGINAL POSTER · SVG</text><text x="40" y="101" font-size="38" font-weight="600">风从河岸来。</text></g></svg>`;
  }
  function blueprintScene(variant = 0) {
    const vector = cyclingScene(variant).match(/<svg[\s\S]*?<\/svg>/)[0];
    return `<style>html,body{margin:0;height:100%;overflow:hidden}body{background:#102d48;color:#a8e6dd;font-family:system-ui,sans-serif}main{height:100%;position:relative;background-image:linear-gradient(#8fe5e312 1px,transparent 1px),linear-gradient(90deg,#8fe5e312 1px,transparent 1px);background-size:24px 24px}svg{width:100%;height:100%;display:block}svg [fill]:not([fill="none"]){fill:none;stroke:#a8e6dd;stroke-width:1.5}svg [stroke]{stroke:#a8e6dd}.label{position:absolute;top:8%;left:6%;letter-spacing:.12em;font-size:10px}.label strong{display:block;font-size:22px;margin-top:7px;letter-spacing:.04em}.note{position:absolute;bottom:6%;right:6%;font-size:9px;letter-spacing:.1em}</style><main>${vector}<div class="label">ORIGINAL LINE STUDY · HTML / CSS<strong>河畔骑行 · 线稿</strong></div><div class="note">WHITE EGRET / BICYCLE / RIVER</div></main>`;
  }
  function minimalScene(variant = 0) {
    return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 720 540" role="img" aria-label="原创示例：白鹭单车极简纸片场景"><rect width="720" height="540" fill="${['#eee7dc', '#e6e8df', '#f0e1d8'][variant % 3]}"/><path d="M0 349Q220 263 387 351T720 338V540H0Z" fill="#a7bdad"/><path d="M0 439Q240 373 720 420V540H0Z" fill="#dac19b"/><circle cx="541" cy="153" r="44" fill="#d4a16c"/><g fill="none" stroke="#4e665d" stroke-width="7" stroke-linecap="round" stroke-linejoin="round"><circle cx="250" cy="370" r="53"/><circle cx="419" cy="370" r="53"/><path d="M250 370L296 279 351 370H250L320 307H393L419 370M351 370L381 267H401M296 279L282 267H262"/></g><ellipse cx="482" cy="299" rx="35" ry="23" fill="#fbf7ed"/><path d="M503 295Q534 271 524 243Q518 224 532 214" fill="none" stroke="#fbf7ed" stroke-width="17" stroke-linecap="round"/><circle cx="535" cy="211" r="13" fill="#fbf7ed"/><path d="M546 210L570 216 546 221Z" fill="#bf8c58"/><circle cx="539" cy="207" r="2.5" fill="#4e665d"/><path d="M471 320L465 346M490 321L497 346" stroke="#bf8c58" stroke-width="4"/><path d="M77 205H154M97 221H132M573 351H633" stroke="#6e8b7c" stroke-width="3"/><g fill="#4e665d" font-family="system-ui,sans-serif"><text x="43" y="53" font-size="11" letter-spacing="3">ORIGINAL PAPER SCENE · SVG</text><text x="43" y="95" font-size="32">轻装上路。</text></g></svg>`;
  }
  function comparisonScene(groupId, variant = 0) {
    return groupId === 1 ? cyclingScene(variant) : groupId === 2 ? posterScene(variant) : groupId === 3 ? blueprintScene(variant) : minimalScene(variant);
  }
  const galleryDirectory = ['OpenAI', 'Anthropic', 'GLM', 'Kimi', '独立创作', '未绑定 Key', '可新增模型'].map((name, i) => ({
    id: i + 1, name: `${name} · 示例组`, platform: ['openai', 'anthropic', 'zhipu', 'kimi', 'openai', 'openai'][i], status: 'active',
  }));
  let nextConfigId = 101;
  const galleryConfigs = galleryDirectory.slice(0, 4).map((group, i) => ({
    config_id: nextConfigId++, group_id: group.id, name: group.name, model: ['openai-fixture', 'anthropic-fixture', 'glm-fixture', 'kimi-fixture'][i], key_id: group.id + 10,
    api_format: i === 0 ? 'responses' : 'chat', reasoning_effort: ['high', 'medium', 'default', 'default'][i], enabled: false,
    interval_minutes: 60, next_at: null, running: false, last_error: null, comparison_member: true,
  }));
  galleryConfigs.push({ config_id: nextConfigId++, group_id: 1, name: '独立创作', model: 'independent-fixture', key_id: 11, api_format: 'chat', reasoning_effort: 'low', enabled: true,
    interval_minutes: 90, next_at: new Date(galleryStart + 18 * 60000).toISOString(), running: false, last_error: null, comparison_member: false });
  const galleryWorks = new Map(galleryConfigs.map((config, i) => [config.config_id, Array.from({ length: 4 }, (_, index) => ({
    id: (i + 1) * 100 + 4 - index, config_id: config.config_id, group_id: config.group_id, round_id: index === 0 && config.comparison_member ? comparisonSequence : null,
    title: `${['河畔慢骑', '几何微风', '骑行线稿', '轻装上路', '独立场景 · 河岸晨风'][i]}${index ? ` · 历史 ${index}` : ''}`, model: config.model, reasoning_effort: config.reasoning_effort,
    created_at: new Date(galleryStart - (index * config.interval_minutes + (config.comparison_member ? 12 : 5)) * 60000).toISOString(), finished_at: new Date(galleryStart - (index * config.interval_minutes + (config.comparison_member ? 12 : 5)) * 60000 + 2200).toISOString(), latency_ms: 1280 + i * 173 + index * 317, status: 'success', error: null, kind: 'html', content: comparisonScene(i + 1, index), mime: 'text/html', prompt: sharedGalleryPrompt,
  }))]));
  let comparisonConfig = { config_ids: galleryConfigs.filter(config => config.comparison_member).map(config => config.config_id), prompt: sharedGalleryPrompt, enabled: true, interval_minutes: 60, next_at: new Date(galleryStart + 42 * 60000).toISOString(), running: false };
  let comparisonRound = savedComparisonRound(comparisonSequence);
  // Only non-subscription groups appear in the catalog. Keep the model name in the team
  // guide and the one visitors can copy from the corresponding group identical.
  const teamModel = 'gpt-5.2';
  function demoCatalog() {
    const listed = { 3: [teamModel, 'gpt-5-mini'], 4: ['kimi-k2'], 5: ['gemini-2.5-flash', 'gemini-2.5-pro'] };
    // A simulated site-local afternoon snapshot, with one gap and a duration-only model.
    const date = new Date(Date.now() + 8 * 3600000).toISOString().slice(0, 10);
    const sample = (model, values, durationOnly = false) => ({ model, hours: values.map((ms, h) => {
      const spread = n => n == null ? { p50: null, p95: null } : { p50: n, p95: Math.round(n * 1.7) };
      return { label: `${String(h).padStart(2, '0')}:00`, first_token: spread(durationOnly ? null : ms),
        duration: spread(ms == null ? null : ms * 6) };
    }) });
    const expires_at = new Date(Date.parse(`${date}T00:00:00+08:00`) + 86400000).toISOString();
    const latency = { date, timezone: 'Asia/Shanghai', expires_at, updated_at: `${date}T15:30:00+08:00`, models: [
      sample(teamModel, [310, 340, 330, 270, 290, 275, 318, 740, 1100, 1240, 760, 920, 1360, 950, 670, 520]),
      sample('kimi-k2', [670, 520, 540, 580, null, 620, 680, 1170, 1380, 1540, 1700, 840, 720, 860, 740, 690], true),
      sample('gemini-2.5-flash', [240, 220, 260, 290, 210, 250, 270, 340, 425, 390, 640, 360, 380, 450, 310, 290]),
    ] };
    return { catalog: true, prices: false, latency, groups: groups.filter(group => listed[group.id]).map(({ id, name, platform }) => ({
      id, name, platform, status: 'ok', models: listed[id].map(model => ({ name: model, known: true, mode: 'chat',
        input_modalities: ['text', 'image'], output_modalities: ['text'], reasoning: { supported: true, efforts: ['low', 'medium', 'high'] },
        context_tokens: 128000, max_output_tokens: 16000 })),
    })) };
  }
  // Only the native reader replaces the placeholders, using keyDetail() below.
  const KEY = 'YOUR_API_KEY', BASE = '[[BASE_URL]]', MODEL = '[[MODEL]]';
  const codexToml = `model = "${MODEL}"\nmodel_provider = "sub2api"\n\n[model_providers.sub2api]\nname = "Sub2API"\nbase_url = "${BASE}/v1"\nenv_key = "SUB2API_API_KEY"\nwire_api = "responses"`;
  const claudeSettings = `{\n  "$schema": "https://json.schemastore.org/claude-code-settings.json",\n  "env": {\n    "ANTHROPIC_BASE_URL": "${BASE}",\n    "ANTHROPIC_AUTH_TOKEN": "${KEY}",\n    "ANTHROPIC_MODEL": "${MODEL}"\n  }\n}`;
  const opencodeConfig = legacy => JSON.stringify(legacy
    ? { $schema: 'https://opencode.ai/config.json', provider: { sub2api: { npm: '@ai-sdk/openai-compatible', name: 'Sub2API', options: { baseURL: `${BASE}/v1`, apiKey: KEY }, models: { [MODEL]: { name: MODEL } } } } }
    : { $schema: 'https://opencode.ai/config.json', model: `sub2api/${MODEL}`, providers: { sub2api: { package: '@opencode/ai/providers/openai-compatible', settings: { baseURL: `${BASE}/v1`, apiKey: KEY }, models: { [MODEL]: { name: MODEL } } } } }, null, 2);
  const exportsOf = (n, pairs) => pairs.map(([name, value]) => [`export ${name}="${value}"`, `set ${name}=${value}`, `$env:${name}="${value}"`][n]).join('\n');
  const perSystem = (pairs, file) => ['macOS / Linux', 'Windows CMD', 'PowerShell'].map((name, n) => ({ name, blocks: [
    { title: ['Terminal', 'Command Prompt', 'PowerShell'][n], content: exportsOf(n, pairs) },
    ...(file ? [{ title: n ? file.windows : file.unix, content: file.content }] : [])] }));
  const guides = new Map([
    // Added: its clients join the official client tabs of the Use Key dialog.
    [1, { text: '免费时段 23:00–09:00；遇到 429 请降低并发。', mode: 'append', base_url: SITE, model: 'gpt-5.2', clients: [
      { name: 'Codex CLI', systems: perSystem([['SUB2API_API_KEY', KEY]], { unix: '~/.codex/config.toml', windows: '%USERPROFILE%\\.codex\\config.toml', content: codexToml }) },
      { name: 'curl 自检', systems: [
        { name: 'macOS / Linux', blocks: [{ title: 'Terminal', content: `curl "${BASE}/v1/models" -H "Authorization: Bearer ${KEY}"` }] },
        { name: 'Windows PowerShell', blocks: [{ title: 'PowerShell', content: `curl.exe "${BASE}/v1/models" -H "Authorization: Bearer ${KEY}"` }] }] },
    ] }],
    // Replace: it takes the place of the official tutorial.
    [2, { text: '本组只支持 Claude Code 与 OpenCode；其他客户端请改用别的分组。', mode: 'replace', base_url: SITE, model: 'claude-sonnet-4-6', clients: [
      { name: 'Claude Code', systems: perSystem([['ANTHROPIC_BASE_URL', BASE], ['ANTHROPIC_AUTH_TOKEN', KEY], ['ANTHROPIC_MODEL', MODEL]], { unix: '~/.claude/settings.json', windows: '%USERPROFILE%\\.claude\\settings.json', content: claudeSettings }) },
      { name: 'OpenCode', systems: [
        { name: 'OpenCode 2.x', blocks: [{ title: '~/.config/opencode/opencode.json', content: opencodeConfig(false) }] },
        { name: 'OpenCode 1.x', blocks: [{ title: '~/.config/opencode/opencode.json', content: opencodeConfig(true) }] }] },
    ] }],
    // Notes alone: one paragraph above the official client tabs.
    [4, '试用额度，请勿外传：把密钥放进 .env，不要写进代码或提交到仓库。'],
  ]);
  // The team key leads from the catalog back to the same model and its illustrated setup.
  guides.set(3, { ...clone(guides.get(1)), model: teamModel, text: '团队共用额度，请勿外传。' });
  for (const guide of guides.values()) {
    if (!guide.clients) continue;
    guide.version = 2;
    for (const client of guide.clients) {
      const slug = { 'Codex CLI': 'codex', 'Claude Code': 'claude', OpenCode: 'opencode' }[client.name];
      if (!slug) continue;
      for (const system of client.systems) system.blocks.unshift({ kind: 'step', title: `配置 ${client.name}`,
        text: '先核对分组和模型，再按下方示例填写。', image: `builtin:${slug}`, caption: '仅为示例，演示值不能用于真实调用。' });
    }
  }
  const served = guide => guide == null ? { text: '' } : typeof guide === 'string' ? { text: guide } : clone(guide);
  const state = {
    schedules: [
      { id: 1, name: '每天夜间免费时段', owner: 'native-account', native_account_id: 1, account_ids: [1], start: '23:00', end: '09:00', timezone: 'Asia/Shanghai', weekdays: [0, 1, 2, 3, 4, 5, 6], enabled: true },
      { id: 2, name: '工作日团队时段', account_ids: [6], start: '09:00', end: '18:00', timezone: 'Asia/Shanghai', weekdays: [0, 1, 2, 3, 4], enabled: false },
      // A rule two accounts are in: the account rows show it as a shared rule.
      { id: 3, name: '夜间运行', account_ids: [2, 4], start: '23:00', end: '09:00', timezone: 'Asia/Shanghai', weekdays: [4], enabled: true },
    ],
    email_templates: [
      { id: 1, color: 'green', name: '账户续费提醒', subject: '账户额度与续费提醒', body: '您好 {username}，您的邮箱 {email} 关联账户最近使用时间为 {last_used_at}，如需调整套餐请及时联系管理员。' },
    ],
    // Only marks the mail history made. A balance colour never lives here: it is computed from the
    // user's balance and today's wallet consumption whenever a summary is read.
    user_mails: new Map([
      [103, { reminded: true, kind: 'idle_reminder', idle_reminder: { at: '2026-11-16T09:00:00+08:00', rule_name: '30 天未活跃提醒' }, reminder_test: null, at: '2026-11-16T09:00:00+08:00', count: 1, tone: 'yellow', tone_label: '已发闲置提醒（30 天未活跃提醒）', tone_at: '2026-11-16T09:00:00+08:00', source: 'mail', has_mail: true }],
    ]),
    // Per balance-rule episode of one user: whether the rule currently applies, and whether the
    // administrator has dismissed this episode's mark. A dismissal ends when the balance next
    // covers today's consumption, so a later drop below it marks the row again.
    episodes: new Map(),
    // Which Helper pages are on, and for whom: all are placed in the visitor's own menu.
    modules: { benchmark: true, pricing: true, guide: true, catalog: true, visibility: { benchmark: 'user', pricing: 'user', guide: 'user', catalog: 'user' } },
  };
  const money2 = value => `$${Number(value).toFixed(2)}`;
  // The balance rule's verdict for one user, recomputed on every read: enabled ordinary users only.
  function episodeOf(user) {
    let state_ = state.episodes.get(user.id);
    if (!state_) { state_ = { below: false, dismissed: false, n: 0 }; state.episodes.set(user.id, state_); }
    return state_;
  }
  function balanceFlag(user) {
    if (user.role !== 'user' || user.status !== 'active' || !(user.usage_today > 0)) return null;
    const episode = episodeOf(user), hit = user.balance < user.usage_today;
    if (!hit) { episode.below = false; episode.dismissed = false; return null; } // recovered: this dismissal is over
    if (!episode.below) { episode.below = true; episode.dismissed = false; episode.n += 1; } // a new episode
    if (episode.dismissed) return null;
    return { id: `demo-bf-${user.id}-${episode.n}`, balance: user.balance, usage: user.usage_today };
  }
  function dismissBalance(user, flagId) {
    if (!(user.usage_today > 0) || !(user.balance < user.usage_today)) return false; // already recovered
    const episode = episodeOf(user);
    if (!episode.below || episode.dismissed || `demo-bf-${user.id}-${episode.n}` !== flagId) return false;
    episode.dismissed = true;
    return true;
  }
  // A row's summary as row_states() serves it: mail marks from the history, and over them the balance
  // mark while the rule applies. The balance mark carries its episode and an expiry, after which the
  // page reads it again instead of trusting the colour.
  function summaryFor(user) {
    const mail = state.user_mails.get(user.id);
    const base = mail ? clone(mail) : { reminded: false, kind: '', idle_reminder: null, reminder_test: null, at: null, count: 0, has_mail: false, source: '' };
    const flag = balanceFlag(user);
    if (flag) {
      const minute = 10 + (user.id % 4); // 10–13 minutes ahead: inside the server's fifteen
      return { ...base, has_mail: !!mail, tone: 'green', source: 'balance',
        tone_label: `余额 ${money2(flag.balance)} 低于今日总消耗（含订阅） ${money2(flag.usage)}`,
        tone_at: null, balance_flag_id: flag.id, balance_expires_at: new Date(Date.now() + minute * 60000).toISOString() };
    }
    if (!mail) return null;
    return base;
  }
  function benchmarkSample(model = 'demo-model', includeUnscored = false) {
    // These are fixed examples, not answers from an external model.
    const answers = [
      ['计算 17 × 23。只输出整数答案。', '391', '391'],
      ['字符串 SUB2API 中有多少个字母（数字不计）？只输出整数。', '6', '6'],
      ['所有蓝球都是圆的。某个物体是蓝球。该物体是否一定是圆的？只输出 YES 或 NO。', 'YES', 'YES'],
      ['将列表 [9, 2, 11, -1] 从小到大排序，只输出 JSON 数组，不加解释。', '[-1,2,9,11]', '[-1,2,9,11]'],
      ['有 3 个盒子，每盒 4 个球，拿走 5 个球，还剩多少？只输出整数。', '7', '8'],
    ];
    const data = { model, score: 4, total: 5, completed: 5, results: answers.map(([question, expected, answer], index) => ({
      question, expected, answer, passed: index < 4, scored: true, latency_ms: 180 + index * 37,
      media: index === 0 ? [{ src: benchmarkMedia.png, mime: 'image/png', alt: '离线 PNG 示例：结果卡片' }]
        : index === 4 ? [{ src: benchmarkMedia.gif, mime: 'image/gif', alt: '离线 GIF 示例：进度动图' }] : [],
    })) };
    if (includeUnscored) Object.assign(data.results[4], { question: '请用一张动图展示当前进度。', expected: '', answer: '', passed: false, scored: false });
    return data;
  }
  function findConfig(id) { return galleryConfigs.find(item => item.config_id === id); }
  function workPreview({ content, prompt, ...work }) {
    return { ...clone(work), preview: content };
  }
  function savedComparisonRound(roundId) {
    const items = comparisonConfig.config_ids.map(configId => {
      const config = findConfig(configId), work = galleryWorks.get(configId)[0];
      return { config_id: configId, group_id: config.group_id, name: config.name, model: work.model, reasoning_effort: work.reasoning_effort, status: work.status, work: workPreview(work) };
    });
    return { id: roundId, prompt: comparisonConfig.prompt, status: 'success', created_at: items[0].work.created_at,
      finished_at: items.map(item => item.work.finished_at).sort().at(-1), items };
  }
  function comparisonDetail() {
    return { config: clone(comparisonConfig), round: clone(comparisonRound), timezone: 'Asia/Shanghai' };
  }
  function galleryFeed(summary = false) {
    const project = summary ? ({ content, prompt, ...work }) => ({ ...clone(work), has_preview: Boolean(content) }) : workPreview;
    const visible = comparisonConfig ? galleryConfigs.filter(group => comparisonConfig.config_ids.includes(group.config_id)) : galleryConfigs;
    const latest = visible.map(group => {
      const works = galleryWorks.get(group.config_id) || [];
      if (!works.length) return null;
      const [head, ...rest] = works;
      return {
        config_id: group.config_id, group_id: group.group_id, name: group.name, model: head.model, reasoning_effort: head.reasoning_effort,
        status: head.status, created_at: head.created_at, round_id: head.round_id ?? null,
        work: project(head),
        history: rest.slice(0, 4).map(project),
        group_name: galleryDirectory.find(entry => entry.id === group.group_id)?.name || group.name,
        platform: galleryDirectory.find(entry => entry.id === group.group_id)?.platform || null,
      };
    }).filter(Boolean).sort((left, right) =>
      Date.parse(right.created_at) - Date.parse(left.created_at) ||
      right.work.id - left.work.id
    );
    const due = [comparisonConfig?.enabled ? comparisonConfig.next_at : null,
      ...visible.filter(group => group.enabled && !comparisonConfig?.config_ids.includes(group.config_id)).map(group => group.next_at)]
      .filter(value => value && Number.isFinite(Date.parse(value))).sort((left, right) => Date.parse(left) - Date.parse(right));
    return { items: latest, next_at: due[0] || null, timezone: 'Asia/Shanghai' };
  }
  // ownership() of native_api.py on the example plans: the account's own plan, or the one rule it is
  // in; nothing where plans overlap, disagree or are switched off.
  function planOf(id) {
    const own = [], shared = [], other = [];
    for (const item of state.schedules) {
      const inIt = item.account_ids.includes(id), mine = item.owner === 'native-account' && item.native_account_id === id;
      if (mine && inIt && item.account_ids.length === 1 && item.enabled !== false) own.push(item);
      else if (item.owner !== 'native-account' && inIt && item.enabled) shared.push(item);
      else if (mine || (inIt && item.owner === 'native-account')) other.push(item);
    }
    return other.length || own.length + shared.length !== 1 ? null : own[0] || shared[0];
  }
  function response(value, status = 200) { return new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } }); }
  function bad(detail, status = 422) { return response({ detail }, status); }

  // ---- 模型价格统计 --------------------------------------------------------------------------------
  // The pricing demo opens as a member. Both portal roles see the same group-wide usage and allocation.
  // The arithmetic is that of helper/pricing_catalog.py, on example rows: the site side is the credits
  // upstream deducted divided by the credits one yuan buys; the reference side is each token count times
  // its unit price. A row without a complete price gets a note and stays out of the totals.
  const BASIS = { credits_per_cny: '10', cny_per_usd: '7.20', effective_at: '2026-12-01T08:00:00+08:00' };
  const REFERENCE_AT = '2026-12-05T02:00:00+00:00';
  const CREDITS = Number(BASIS.credits_per_cny), RATE = Number(BASIS.cny_per_usd);
  const unit = (input, output, cache_read = null, cache_write = null) => ({ input, output, cache_read, cache_write });
  // model, requests, input, output, cache read, cache write, reference unit prices (US$ per million; none
  // when the price library has no entry), credits upstream deducted, cost before the group/user multiplier
  // 全站用户按请求模型汇总的余额用量，不受演示用户的 Key 绑定影响。
  const GROUP_USAGE = {
    3: [
      ['gpt-5.2', 12840, 18345000, 4210000, 123456, 0, unit(1.25, 10, 0.125), 3278.5, 6542.1],
      ['gpt-5-mini', 5340, 9450000, 1860000, 45000, 0, unit(0.25, 2, 0.025), 480, 240.15],
      ['team-finetune', 620, 2400000, 310000, 0, 0, unit(3, 12), 600, 800],
      ['private-finetune', 150, 900000, 120000, 0, 0, null, 150, 300],
    ],
    5: [
      ['gemini-2.5-pro', 2150, 9450000, 1860000, 345000, 0, unit(1.25, 10, 0.125), 1750, 3500],
      ['gemini-2.5-flash', 8800, 12400000, 3180000, 60000, 0, unit(0.3, 2.5, 0.03), 840, 1680],
    ],
  };
  const SUPPLIED = new Set(['team-finetune']); // priced by the administrator: a reference, not an official price
  const CATEGORIES = [['input_tokens', 'input'], ['output_tokens', 'output'], ['cache_read_tokens', 'cache_read'], ['cache_write_tokens', 'cache_write']];
  // The server's three ways to write an amount: money_text, _operand and percent_text.
  const round = (value, digits) => Math.round(value * 10 ** digits) / 10 ** digits;
  const fixed = value => { const [whole, fraction] = value.toFixed(8).split('.'); return `${whole === '-0' && !Number(fraction) ? '0' : whole}.${fraction.replace(/0+$/, '').padEnd(2, '0')}`; };
  const operand = value => value == null ? null : value === 0 ? '0' : String(round(value, 8));
  const percent = (difference, reference) => { const value = (difference / reference * 100).toFixed(2); return value === '-0.00' ? '0.00' : value; };
  function usageRow([model, requests, input, output, cacheRead, cacheWrite, prices, paid, cost]) {
    const supplied = SUPPLIED.has(model), counts = { input_tokens: input, output_tokens: output, cache_read_tokens: cacheRead, cache_write_tokens: cacheWrite };
    const parts = CATEGORIES.map(([field, kind]) => {
      const tokens = counts[field], price = prices?.[kind] ?? null;
      return { kind, tokens: String(tokens), unit_usd_million: price == null ? null : String(price),
        subtotal_usd: operand(price == null ? tokens ? null : 0 : round(tokens * price / 1e6, 8)) };
    });
    const usd = parts.some(part => part.subtotal_usd === null) ? null : round(parts.reduce((sum, part) => sum + Number(part.subtotal_usd), 0), 8);
    const multiplier = cost > 0 ? round(paid / cost, 6) : null;
    const effective = units => units && multiplier != null ? Object.fromEntries(Object.entries(units).map(([key, value]) => [key, value == null ? null : round(value * multiplier, 6)])) : null;
    const site = round(paid / CREDITS, 8), reference = usd === null ? null : round(usd * RATE, 8), difference = reference === null ? null : round(site - reference, 8);
    const comparison = { source: usd === null ? null : supplied ? 'custom' : 'catalog', status: usd === null ? 'unpriced' : 'ok', site_cny: fixed(site),
      reference_usd: usd === null ? null : fixed(usd), reference_cny: reference === null ? null : fixed(reference),
      difference_cny: difference === null ? null : fixed(difference), percent: reference > 0 ? percent(difference, reference) : null };
    if (usd === null) comparison.missing = { reference_cny: '未收录参考价' };
    return { model, requests, ...counts, total_tokens: input + output + cacheRead + cacheWrite, cost, actual_cost: paid, multiplier,
      official: usd !== null && !supplied ? prices : null, actual: effective(usd !== null && !supplied ? prices : null),
      ...(supplied && usd !== null ? { custom: prices, actual: effective(prices) } : {}), price_source: comparison.source, comparison,
      calculation: { paid: operand(paid), standard_cost: operand(cost), reference_model: usd === null ? null : model, parts,
        ...(usd === null ? {} : { break_even_credits: operand(round(usd * RATE * CREDITS, 8)) }) } };
  }
  function totalsOf(rows) {
    if (!rows.length) return null;
    const paid = rows.reduce((sum, row) => sum + row.actual_cost, 0), usd = rows.reduce((sum, row) => sum + Number(row.comparison.reference_usd), 0);
    const site = round(paid / CREDITS, 8), reference = round(usd * RATE, 8), difference = round(site - reference, 8);
    return { rows: rows.length, actual_cost: fixed(paid), site_cny: fixed(site), reference_usd: fixed(usd), reference_cny: fixed(reference),
      difference_cny: fixed(difference), percent: reference > 0 ? percent(difference, reference) : null };
  }
  function pricing(query) {
    const eligible = groups.filter(group => group.status === 'active' && group.subscription_type === 'standard' && !group.is_exclusive);
    const group_id = query.has('group_id') ? Number(query.get('group_id')) : eligible[0].id;
    if (!eligible.some(group => group.id === group_id)) return bad('该分组不可用于价格统计', 403);
    const rows = (GROUP_USAGE[group_id] || []).map(usageRow).sort((a, b) => (a.actual_cost === null) - (b.actual_cost === null) || b.actual_cost - a.actual_cost || a.model.localeCompare(b.model));
    const judged = source => rows.filter(row => row.comparison.source === source), official = judged('catalog'), custom = judged('custom');
    const excluded = judged(null);
    const excludedPaid = excluded.reduce((sum, row) => sum + row.actual_cost, 0);
    const standard = rows.reduce((sum, row) => sum + row.cost, 0);
    const paid = rows.reduce((sum, row) => sum + row.actual_cost, 0);
    // Aggregated original-price payments, never individual orders. Only this group's shares enter its fee.
    const costs = [
      { platform: 'openai', name: 'OpenAI', annual: true, entries: 1, paid_cny: '4800.00', shares: [[3, 60], [5, 40]] },
      { platform: 'gemini', name: 'Gemini', annual: false, entries: 2, paid_cny: '80.00', shares: [[3, 75], [5, 25]] },
    ];
    const cost_breakdown = costs.map(({ shares, ...item }) => {
      const monthly = Number(item.paid_cny) / (item.annual ? 12 : 1);
      return { ...item, monthly_cny: fixed(monthly), allocations: shares.map(([id, percent]) => ({
        group_id: id, group_name: eligible.find(g => g.id === id)?.name, current: id === group_id,
        percent: operand(percent), amount_cny: fixed(monthly * percent / 100),
      })) };
    });
    const base = cost_breakdown.reduce((sum, item) => sum + Number(item.allocations.find(a => a.current).amount_cny), 0);
    const categories = [
      { category: 'network', name: '网络', entries: 1, amount_cny: '35.00' },
      { category: 'electricity', name: '电费', entries: 1, amount_cny: '22.00' },
      { category: 'fees', name: '手续费', entries: 2, amount_cny: '3.00' },
    ];
    const total = categories.reduce((sum, item) => sum + Number(item.amount_cny), 0);
    const overhead = { categories, total_cny: fixed(total), group_count: eligible.length, share_cny: fixed(total / eligible.length) };
    const monthly = base + total / eligible.length;
    const feeCredits = monthly * CREDITS;
    const ratio = feeCredits / standard, suggested = Math.max(1, Math.ceil(feeCredits * 1000 / standard)) / 1000;
    const coverage = paid / feeCredits * 100;
    // If rounding to cents of a percent would hide a difference, preserve its direction.
    const coverageText = coverage.toFixed(2) === '100.00' && paid !== feeCredits ? String(coverage) : coverage.toFixed(2);
    // Only the site's rolling 30-day range qualifies for a group estimate.
    const now = Date.now() + 8 * 3600000;
    const day = offset => new Date(now - offset * 86400000).toISOString().slice(0, 10);
    const start_date = query.get('start_date') || day(29), end_date = query.get('end_date') || day(0);
    const rolling = start_date === day(29) && end_date === day(0);
    return { start_date, end_date, group_id,
      group_estimate: !rolling || !standard ? null : { monthly_cny: fixed(monthly), standard_credits: fixed(standard),
        source: 'paid', cost_breakdown, base_monthly_cny: fixed(base), overhead, credits_per_cny: String(CREDITS), actual_credits: fixed(paid), actual_cny: fixed(paid / CREDITS),
        fee_comparison: paid > feeCredits ? '>' : paid < feeCredits ? '<' : '=',
        lower_multiplier: null, upper_multiplier: null, status: paid < feeCredits ? 'loss' : 30 * paid <= 31 * feeCredits ? 'balanced' : 'profit',
        effective_multiplier: String(round(paid / standard, 6)), break_even_multiplier: String(round(ratio, 6)),
        suggested_multiplier: suggested <= 999999.999 ? String(suggested) : null,
        difference_cny: fixed(paid / CREDITS - monthly), coverage_percent: coverageText, reason: '' },
      groups: eligible.map(({ id, name, platform, subscription_type }) => ({ id, name, platform, subscription_type })), catalog: true,
      models: rows, summary: { rows: rows.length, unpriced: rows.length - official.length - custom.length, estimated: 0,
        actual_cost: fixed([...official, ...custom].reduce((sum, row) => sum + row.actual_cost, 0)), net: null, coverage: 'ok' },
      comparison: { basis: BASIS, break_even_credits_per_usd: String(round(CREDITS * RATE, 8)), reference_at: REFERENCE_AT,
        official: totalsOf(official), custom: totalsOf(custom), excluded: excluded.length, scope: 'standard',
        ...(excluded.length ? { excluded_usage: { actual_cost: fixed(excludedPaid), site_cny: fixed(excludedPaid / CREDITS) } } : {}) } };
  }
  function node(tag, attrs = {}, ...children) {
    const element = document.createElement(tag);
    for (const [name, value] of Object.entries(attrs)) {
      if (value === undefined || value === null || value === false) continue;
      if (name === 'class') element.className = value;
      else if (name === 'text') element.textContent = value;
      else if (name.startsWith('on')) element.addEventListener(name.slice(2), value);
      else if (['value', 'checked', 'disabled', 'hidden', 'readOnly'].includes(name)) element[name] = value;
      else element.setAttribute(name, value === true ? '' : String(value));
    }
    for (const child of children.flat(Infinity)) if (child !== null && child !== undefined && child !== false) element.append(child instanceof Node ? child : document.createTextNode(String(child)));
    return element;
  }
  const listeners = [];
  const changed = () => { for (const listen of listeners) listen('data'); };

  // ---- Guide step images in memory ---------------------------------------------------------------
  // An upload holds at most 2 MiB of PNG, JPEG or WebP bytes, as the Helper accepts. The raw body is
  // re-read into a data URL; nothing leaves the page, and nothing is written anywhere durable.
  const IMAGE_TYPES = { 'image/png': 'png', 'image/jpeg': 'jpeg', 'image/webp': 'webp' };
  async function uploadImage(raw, groupId) {
    const type = (raw?.type || '').toLowerCase();
    if (!IMAGE_TYPES[type]) return bad('只接受 PNG、JPEG 或 WebP 图片。');
    if (!raw.size || raw.size > 2 * 1024 * 1024) return bad('图片大小须在 2 MiB 以内。');
    if (images.size >= 64) return bad('示例图片过多，请刷新页面重置。');
    const bytes = new Uint8Array(await raw.arrayBuffer());
    const parts = [];
    for (let at = 0; at < bytes.length; at += 8192) parts.push(String.fromCharCode(...bytes.subarray(at, at + 8192)));
    const id = imageId(imageSeq++);
    images.set(id, { groupId, src: `data:${type};base64,` + btoa(parts.join('')) });
    return { id };
  }
  function readImage(id, groupId, member) {
    const image = images.get(id);
    const referenced = () => guides.get(groupId)?.clients?.some(client => client.systems.some(system =>
      system.blocks.some(block => block.kind === 'step' && block.image === id)));
    if (!image || image.groupId !== groupId || (member && !referenced())) return bad('示例图片不存在。', 404);
    return { src: image.src };
  }
  // Keep links inside the repository prefix. Only advertise pages implemented by the demo.
  function guideLinks() {
    const absolute = route => new URL(route + '/', assetRoot).href;
    return { keys: absolute('keys'), models: absolute('custom/catalog') };
  }

  // ---- The Helper's API, answered from memory ------------------------------------------------------
  async function helperApi(endpoint, method, data, query, raw) {
    const path = '/_helper/api/' + endpoint;
    if (endpoint === 'session/revoke' && method === 'POST') return { ok: true };
    if (endpoint === 'native/fingerprint-resources' && method === 'GET') return { items: [] };
    if (/^accounts\/\d+\/fingerprint/.test(endpoint)) {
      const account = accounts.find(item => item.id === Number(endpoint.split('/')[1]));
      if (method === 'GET' && endpoint.endsWith('/models')) {
        const models = { openai: ['gpt-6.3-astra', 'gpt-5.6-luna'], anthropic: ['claude-sonnet-5.6'], gemini: ['gemini-4-neon'] };
        return { items: (models[account?.platform] || []).map(id => ({ id, supported: true })) };
      }
      if (method === 'GET') return { ...defaultPolicy, enabled: false, isolated: false, running: false, resource: null,
        ...fingerprintJobs.get(account?.id) };
      if (method === 'POST' && endpoint.endsWith('/resources/check')) {
        return { ok: true, action: null, message: '示例测试组和专用 Key 绑定正常。静态演示不访问原站。' };
      }
      const block = dispatchBlock(account);
      if (method === 'POST' && endpoint.endsWith('/fingerprint/preview') && data?.action === 'test' && block) {
        return bad({ ...block, code: 'dispatch_paused', message: `${block.reason}，本次未发起指纹检测。` }, 409);
      }
      return bad('静态演示不创建测试资源，也不会调用模型。', 409);
    }
    if (endpoint === 'status') return { timezone: 'Asia/Shanghai', mail_configured: true, mail_problem_text: null };
    // key_guides.py: an administrator keeps a guide per group; a member reads the guide of the group
    // their own key is bound to, and never names a group.
    const groupGuide = endpoint.match(/^native\/groups\/(\d+)\/key-guide$/);
    if (groupGuide) {
      const id = Number(groupGuide[1]);
      if (!groups.some(group => group.id === id)) return bad('分组不存在或管理员 Key 无权访问', 404);
      if (method === 'PUT') {
        const value = clone(data);
        // KeyGuide.stored(): nothing kept without notes or clients; notes alone when nothing else is set.
        if (!value.text && !value.clients?.length) guides.delete(id);
        else guides.set(id, !value.clients?.length && !value.base_url && !value.model && value.mode === 'append' ? value.text : value);
      }
      return served(guides.get(id));
    }
    const keyGuide = endpoint.match(/^native\/keys\/(\d+)\/key-guide$/);
    if (keyGuide && method === 'GET') {
      const key = keys.find(item => item.id === Number(keyGuide[1]));
      if (!key) return bad('密钥不存在或无权查看', 404);
      // The verified owner and group the reader checks a key detail against. An unbound key has no
      // group, and therefore no guide; the group header is absent in that case.
      const headers = { 'Content-Type': 'application/json', 'X-Guide-User-Id': String(key.user_id) };
      if (key.group_id != null) headers['X-Guide-Group-Id'] = String(key.group_id);
      return new Response(JSON.stringify(served(guides.get(key.group_id))), { status: 200, headers });
    }
    // Images of a key guide: the administrator of the group uploads or pastes them, and the holder of a
    // key in that group reads the ones the saved document names. Raw bodies never parse as JSON.
    let guideImage = endpoint.match(/^native\/groups\/(\d+)\/key-guide\/images$/);
    if (guideImage && method === 'POST') return uploadImage(raw, Number(guideImage[1]));
    guideImage = endpoint.match(/^native\/(groups|keys)\/(\d+)\/key-guide\/images\/([0-9a-f]{32})$/);
    if (guideImage && method === 'GET') {
      const member = guideImage[1] === 'keys', id = Number(guideImage[2]);
      const groupId = member ? keys.find(key => key.id === id && key.user_id === ME)?.group_id : id;
      return readImage(guideImage[3], groupId, member);
    }
    let native = path.match(/^\/_helper\/api\/users\/mail-summaries$/);
    if (native && method === 'GET') {
      const ids = query.getAll('user_id').map(Number);
      if (!ids.length || ids.length > 100 || ids.some(id => !Number.isInteger(id) || id < 1)) return bad('一次最多查询 100 个用户。', 422);
      if (query.get('refresh') === 'true' && new Set(ids).size !== 1) return bad('refresh 仅支持单个用户', 422);
      const items = [];
      for (const id of new Set(ids)) {
        const user = users.find(item => item.id === id);
        if (!user) continue;
        // Every read recomputes the balance verdict from the balance as it is now, so a top-up or a
        // dismissal is reflected the next time the page asks; the server-side live wallet check behind
        // refresh=true is this same recompute on a wallet the page itself keeps.
        const summary = summaryFor(user);
        if (summary) items.push({ user_id: id, ...summary });
      }
      return { items };
    }
    native = path.match(/^\/_helper\/api\/users\/(\d+)(\/email|\/balance-flag\/dismiss|\/mail-marks\/clear)?$/);
    if (native) {
      const user = users.find(item => item.id === Number(native[1]));
      if (!user) return bad('示例用户不存在。', 404);
      if (!native[2] && method === 'GET') {
        const templates = [
          ...state.email_templates.map(item => ({ id: `template:${item.id}`, name: item.name, subject: item.subject, body: item.body, color: item.color, builtin: false })),
          { id: 'builtin:inactive', name: '长期未使用提醒', subject: '账户长期未使用提醒', body: '您好 {username}，您的账户已较长时间未使用，如需继续使用请及时登录查看。', color: 'yellow', builtin: true },
          { id: 'builtin:maintenance', name: '服务维护通知', subject: '服务维护通知', body: '您好 {username}，服务将进行例行维护，请提前做好安排。', color: 'gray', builtin: true },
        ];
        return { ...clone(user), templates };
      }
      if (native[2] === '/email' && method === 'POST') {
        if (!data.subject?.trim() || !data.body?.trim()) return bad('请填写邮件标题和正文。');
        const prev = state.user_mails.get(user.id), now = new Date().toISOString();
        const tpl = String(data.template_id || '');
        const tone = tpl === 'builtin:inactive' ? 'yellow' : tpl === 'builtin:maintenance' ? 'gray'
          : (state.email_templates.find(item => `template:${item.id}` === tpl) || {}).color || null;
        const base = prev || { reminded: false, kind: 'manual_native', idle_reminder: null, reminder_test: null, count: 0, source: 'mail' };
        const next = { ...base, count: (base.count || 0) + 1, at: base.reminded ? base.at : now, has_mail: true, source: 'mail' };
        if (tone) Object.assign(next, { tone, tone_label: '已发模板邮件', tone_at: now });
        state.user_mails.set(user.id, next);
        changed();
        return { ok: true, demo: true };
      }
      // Only this episode's mark clears: an id that has moved on is a conflict, as the server says it.
      if (native[2] === '/balance-flag/dismiss' && method === 'POST') {
        if (!dismissBalance(user, String(data.balance_flag_id || ''))) return bad('余额标记已变化或已解除，请刷新后重试', 409);
        changed();
        return { ok: true };
      }
      // The mail marks clear apart from the balance mark: the history stays, the tint goes.
      if (native[2] === '/mail-marks/clear' && method === 'POST') {
        state.user_mails.delete(user.id);
        changed();
        return { ok: true };
      }
    }
    // native_api.py: what the account rows show about each account, its one valid, switched-on plan.
    native = path.match(/^\/_helper\/api\/accounts\/schedule-summaries$/);
    if (native && method === 'GET') {
      const ids = query.getAll('account_id').map(Number);
      if (!ids.length || ids.length > 100 || ids.some(id => !Number.isInteger(id) || id < 1)) return bad('一次最多查询 100 个账号。', 422);
      const items = [];
      for (const id of new Set(ids)) {
        if (!accounts.some(account => account.id === id)) continue; // only what the administrator's Key can see
        const plan = planOf(id), job = fingerprintJobs.get(id);
        if (!plan && !job) continue;
        const item = { account_id: id };
        if (plan) Object.assign(item, { mode: plan.owner === 'native-account' ? 'window' : 'rule', name: plan.name, start: plan.start, end: plan.end, timezone: plan.timezone, weekdays: plan.weekdays });
        if (job) item.fingerprint = { enabled: job.enabled, isolated: job.isolated, stop_unconfirmed: false, running: false, skipped: !!job.last_skip };
        items.push(item);
      }
      return { items };
    }
    native = path.match(/^\/_helper\/api\/accounts\/(\d+)\/schedule$/);
    if (native) {
      const id = Number(native[1]), account = accounts.find(item => item.id === id);
      if (!account) return bad('示例账号不存在。', 404);
      const isInWindow = rule => {
        const parts = new Intl.DateTimeFormat('en-GB', { timeZone: rule.timezone, hour: '2-digit', minute: '2-digit', hourCycle: 'h23', weekday: 'short' }).formatToParts(new Date());
        const part = kind => parts.find(item => item.type === kind)?.value;
        const day = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'].indexOf(part('weekday'));
        const clock = part('hour') + ':' + part('minute');
        return rule.start < rule.end ? rule.weekdays.includes(day) && clock >= rule.start && clock < rule.end : (clock >= rule.start && rule.weekdays.includes(day)) || (clock < rule.end && rule.weekdays.includes((day + 6) % 7));
      };
      let plan = state.schedules.find(item => item.owner === 'native-account' && item.native_account_id === id);
      let conflict = state.schedules.find(item => item.enabled && item.account_ids.includes(id) && item !== plan);
      if (method === 'PUT') {
        if (data.mode === 'all_day' && data.remove_from_schedule_id) {
          const target = state.schedules.find(item => item.id === data.remove_from_schedule_id && item !== plan);
          if (!target || !target.account_ids.includes(id)) return bad('未找到包含该账号的时段规则。', 404);
          target.account_ids = target.account_ids.filter(n => n !== id);
          if (!target.account_ids.length) target.enabled = false;
          account.schedulable = true;
          conflict = undefined;
        } else if (conflict && !(data.mode === 'rule' && data.schedule_id === conflict.id)) {
          return bad('此账号由其他计划管理，请先在原计划中停用或移出。', 409);
        } else if (data.mode === 'rule') {
          const target = state.schedules.find(item => item.id === data.schedule_id && item.owner !== 'native-account');
          if (!target) return bad('所选时段规则不存在。', 404);
          if (plan) state.schedules.splice(state.schedules.indexOf(plan), 1);
          plan = undefined;
          if (!target.account_ids.includes(id)) target.account_ids.push(id);
          if (target.enabled) { account.schedulable = isInWindow(target); conflict = target; }
        } else if (data.mode === 'window') {
          if (!/^\d{2}:\d{2}$/.test(data.start || '') || !/^\d{2}:\d{2}$/.test(data.end || '') || data.start === data.end || !data.weekdays?.length) return bad('请填写有效时间，并至少选择一天。');
          try { new Intl.DateTimeFormat('en', { timeZone: data.timezone }).format(new Date()); } catch (_) { return bad('无效时区。'); }
          const saved = { ...clone(data), id: plan?.id || ++sequence, name: data.name?.trim() || plan?.name || (account.name + ' · 运行时段'), owner: 'native-account', native_account_id: id, account_ids: [id], enabled: true };
          if (plan) state.schedules.splice(state.schedules.indexOf(plan), 1, saved); else state.schedules.push(saved);
          plan = saved;
          account.schedulable = isInWindow(plan);
        } else if (data.mode === 'all_day') {
          account.schedulable = true;
          if (plan) state.schedules.splice(state.schedules.indexOf(plan), 1);
          plan = undefined;
        } else return bad('请选择全天、已有规则或指定时段。');
        changed();
      }
      const available_schedules = state.schedules.filter(item => item.owner !== 'native-account').map(item => ({
        id: item.id, name: item.name, start: item.start, end: item.end, timezone: item.timezone, weekdays: item.weekdays, account_count: item.account_ids.length, enabled: !!item.enabled,
      }));
      const shared_schedule = conflict ? { id: conflict.id, name: conflict.name, start: conflict.start, end: conflict.end, timezone: conflict.timezone, weekdays: conflict.weekdays, account_count: conflict.account_ids.length, enabled: !!conflict.enabled } : null;
      const job = fingerprintJobs.get(id);
      const fingerprint = job && { enabled: job.enabled, isolated: job.isolated, running: false, streak: job.streak,
        last_skip: job.last_skip && { at: job.last_skip.at },
        last: job.last && { status: job.last.status, manual: job.last.manual } };
      return { account_id: id, account_name: account.name, schedulable: account.schedulable, dispatch_block: dispatchBlock(account), fingerprint, mode: shared_schedule ? 'rule' : plan ? 'window' : 'all_day', managed: !!(plan || shared_schedule), read_only: !!conflict, conflict: conflict ? `此账号当前由规则「${conflict.name}」管理（共 ${conflict.account_ids.length} 个账号）。` : null, schedule_id: shared_schedule?.id ?? null, shared_schedule, available_schedules, name: plan?.name || (account.name + ' · 运行时段'), start: plan?.start || '23:00', end: plan?.end || '09:00', timezone: plan?.timezone || 'Asia/Shanghai', weekdays: plan?.weekdays || [0, 1, 2, 3, 4, 5, 6], last_error: null };
    }
    if (endpoint.startsWith('portal/')) {
      const rest = endpoint.slice('portal/'.length);
      if (rest === 'session' && method === 'POST') return { session: 'demo-portal-session', role: bodyClass.contains('demo-pricing') ? 'user' : 'admin' };
      // The portal learns only the switches: a page placed on the admin side reads as offline.
      if (rest === 'modules' && method === 'GET') return Object.fromEntries(['benchmark', 'pricing', 'guide', 'catalog'].map(key => [key, state.modules[key] && state.modules.visibility[key] !== 'admin']));
      if (rest === 'models' && method === 'GET') return pricing(query);
      if (rest === 'guide' && method === 'GET') return { document: window.helperDemoGuideContent, links: guideLinks() };
      if (rest === 'catalog' && method === 'GET') return { ...demoCatalog(), ...(query.get('view') === 'quick' ? { pending: false } : {}) };
      if (rest === 'gallery/previews' && method === 'POST') return previewBatch(data);
      if (/^gallery(?:\/feed|\/comparison|\/configs\/\d+\/works\/\d+)$/.test(rest) && method === 'GET') return galleryApi('/api/' + rest, query);
      return bad('示例接口不存在。', 404);
    }
    return bad('静态演示不提供此接口；没有向外部服务发送请求。', 404);
  }
  // The member's own key detail, as upstream serves it: GET /api/v1/keys/<id>, verified to belong to
  // the signed-in visitor and carrying the key's value. Only the auto-fill in the group's guide pane
  // reads it; the value is the per-key demonstration string, never a credential of any site.
  function keyDetail(id) {
    const key = keys.find(item => item.id === id);
    if (!key || key.user_id !== ME) return bad('API key not found', 404);
    return {
      code: 0, message: 'success',
      data: {
        id: key.id, user_id: key.user_id, key: demoKeyValue(key.id), name: key.name, group_id: key.group_id,
        status: key.status, created_at: created,
      },
    };
  }
  // What the gallery page reads. It never writes: runs and settings belong to the management console,
  // which this demo does not have.
  function previewBatch(data) {
    const works = data?.works;
    if (!Array.isArray(works) || !works.length || works.length > 16 || works.some(pair =>
      !Number.isSafeInteger(pair?.config_id) || pair.config_id < 1 || !Number.isSafeInteger(pair.work_id) || pair.work_id < 1)) {
      return bad('预览请求格式无效。', 422);
    }
    const items = [], deferred = [], seen = new Set();
    const visible = new Set(galleryFeed(true).items.flatMap(item => [item.work, ...item.history]).map(work => `${work.config_id}:${work.id}`));
    let budget = 240 * 1024;
    const encoder = new TextEncoder();
    for (const pair of works) {
      const { config_id, work_id } = pair, key = `${config_id}:${work_id}`;
      if (seen.has(key) || !visible.has(key)) continue;
      seen.add(key);
      const work = galleryWorks.get(config_id)?.find(w => w.id === work_id);
      if (!work?.content) continue;
      const { group_id, id, kind, mime } = work;
      const preview = kind === 'text' ? work.content.slice(0, 2000) : work.content;
      const bytes = encoder.encode(preview).length;
      const item = { config_id, group_id, id, kind, mime, preview };
      const cost = encoder.encode(JSON.stringify(item)).length + 1;
      if (bytes > 128 * 1024 || cost > 240 * 1024) continue;
      if (cost > budget) deferred.push({ config_id, work_id });
      else { items.push(item); budget -= cost; }
    }
    return { items, deferred };
  }
  function galleryApi(path, query) {
    if (path === '/api/gallery/feed') {
      if (query?.get('view') !== 'summary') return galleryFeed();
      const feed = galleryFeed(true);
      // The demo snapshot is immutable and contains no user's data. Match the production
      // revision format without adding network or crypto dependencies to the offline site.
      const revision = '1'.repeat(64);
      return revision === query.get('revision') ? { unchanged: true, revision } : { ...feed, revision };
    }
    if (path === '/api/gallery/comparison') return comparisonDetail();
    const work = path.match(/^\/api\/gallery\/configs\/(\d+)\/works\/(\d+)$/);
    if (work && (!comparisonConfig || comparisonConfig.config_ids.includes(Number(work[1])))) {
      const item = (galleryWorks.get(Number(work[1])) || []).find(entry => entry.id === Number(work[2]));
      if (item) return clone(item);
    }
    return bad('示例作品不存在。', 404);
  }

  // Every request goes to this page's memory. Anything else, and any other origin, is refused before it is sent.
  window.__DEMO_REQUESTS__ = [];
  window.fetch = async (input, init = {}) => {
    const url = new URL(typeof input === 'string' ? input : input.url, location.href);
    const method = (init.method || 'GET').toUpperCase();
    window.__DEMO_REQUESTS__.push({ path: url.pathname + url.search, method });
    await new Promise(done => setTimeout(done, 150)); // a request takes a moment, as one over a network does
    // Simulate the two same-origin reads outside the Helper API without a network request.
    if (url.origin === location.origin && method === 'GET') {
      const scheduled = url.pathname.match(/^\/api\/v1\/admin\/accounts\/(\d+)\/scheduled-test-plans$/);
      if (scheduled) {
        const id = Number(scheduled[1]);
        const models = { 1: 'gpt-6.3-astra', 2: 'gpt-5.6-luna', 3: 'claude-sonnet-5.6' };
        return response(models[id] ? [{ id, account_id: id, model_id: models[id], enabled: true }] : []);
      }
      const detail = url.pathname.match(/^\/api\/v1\/keys\/(\d+)$/);
      if (detail) {
        const result = keyDetail(Number(detail[1]));
        return result instanceof Response ? result : response(result);
      }
    }
    if (url.origin !== location.origin || !url.pathname.startsWith('/_helper/api/')) throw new Error('静态演示禁止外发请求。');
    // JSON bodies parse as before; the raw binary of an image upload is handed over as it is.
    let data;
    if (typeof init.body === 'string') { try { data = init.body ? JSON.parse(init.body) : {}; } catch (_) { return bad('演示请求格式无效。'); } }
    const value = await helperApi(url.pathname.slice('/_helper/api/'.length), method, data ?? {}, url.searchParams, typeof init.body === 'string' ? null : init.body);
    return value instanceof Response ? value : response(clone(value));
  };

  const isDark = () => document.documentElement.classList.contains('dark');
  function setTheme(dark) {
    document.documentElement.classList.toggle('dark', dark); document.documentElement.dataset.theme = dark ? 'dark' : 'light';
    for (const listen of listeners) listen('theme');
  }
  if (galleryDemo) {
    // sub2api hands an embedded page the theme in its address (feature.js reads it for the price page itself).
    const theme = new URLSearchParams(location.search).get('theme');
    if (theme === 'dark' || theme === 'light') setTheme(theme === 'dark');
    const controller = window.helperGallery(document.getElementById('demo-gallery-main'), {
      timezone: 'Asia/Shanghai',
      request: async (path, method = 'GET', body, { signal } = {}) => {
        const result = await fetch('/_helper/api/portal' + path, { credentials: 'omit', method, signal,
          ...(body !== undefined ? { body: JSON.stringify(body) } : {}) });
        const data = await result.json();
        if (!result.ok) throw Object.assign(new Error(data.detail || '离线示例暂时无法打开。'), { status: result.status });
        return data;
      },
    });
    window.addEventListener('pagehide', () => controller.destroy(), { once: true });
  } else if (resultDemo) {
    const result = window.helperBenchmarkResults(benchmarkSample('demo-model', true), { groupName: '离线示例分组' });
    document.getElementById('demo-result-main').append(result);
  } else if (bodyClass.contains('demo-site')) {
    // Return a fixed session to the production bridge, without reading or writing any browser credential:
    // it only checks that a session exists. This adapter is never served by Helper.
    const getItem = Storage.prototype.getItem;
    Storage.prototype.getItem = function (key) { return key === 'auth_token' ? 'demo-native-jwt' : getItem.call(this, key); };
  }
  document.getElementById('demo-theme')?.addEventListener('click', () => setTheme(!isDark()));
  document.getElementById('demo-reset')?.addEventListener('click', () => location.reload());
  const themeLabel = document.getElementById('demo-theme');
  if (themeLabel) themeLabel.textContent = isDark() ? '浅色' : '深色';

  // The balance form is the site's own: the adapter only keeps the number the row shows next time.
  function deposit(id, amount) {
    const user = users.find(item => item.id === id);
    if (!user || !Number.isFinite(amount) || amount <= 0) return false;
    user.balance = Math.round((user.balance + amount) * 100) / 100;
    changed();
    return true;
  }

  // What demo-site.js, the stand-in for the site's pages, needs.
  window.helperDemo = { base, assetRoot, SITE, node, data: { accounts, users, groups, keys }, deposit, isDark, setTheme, listen: listen => listeners.push(listen) };
})();
