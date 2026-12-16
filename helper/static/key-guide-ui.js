/* Editor and reader for a group's key guide, shared by the native row dialogs.
 * Tabs and code boxes follow the upstream Use Key modal (UseKeyModal.vue, LGPL-3.0; see
 * THIRD_PARTY_NOTICES.md and LICENSES/). Vanilla DOM only: text always goes in through
 * textContent, and nothing here reads a key, a URL query or the network.
 *
 * Document: {text, mode: 'append' | 'replace', base_url, model, clients: [{name, systems:
 * [{name, blocks}] }]}. A block is either a copyable code box {title, content} (the original
 * shape, unchanged) or a picture step {kind: 'step', title, text, image, caption} drawn by the
 * shared helperGuideSteps component. Notes alone ({text}) are what the first version kept and
 * are still accepted. A document with steps (or one saved from such a document) carries
 * version: 2, so an editor from before steps existed is refused instead of dropping them.
 *
 * Placeholders in code content: [[BASE_URL]], [[MODEL]], and the member's own key as either
 * [[API_KEY]] or the written word YOUR_API_KEY. The key is only ever substituted when the
 * caller hands one in for this one reader; editor previews and everything else keep the
 * placeholders. Expansion is a single pass over the original text, never recursive.
 */
'use strict';
(() => {
  if (window.helperKeyGuideUI) return;
  const BASE = '[[BASE_URL]]', MODEL = '[[MODEL]]', KEY = 'YOUR_API_KEY';
  const SYSTEMS = ['macOS / Linux', 'Windows CMD', 'PowerShell'];
  const SHELLS = ['Terminal', 'Command Prompt', 'PowerShell'];
  // In this order: the bracketed key tokens win over the bare word inside them, and an address
  // template may add /v1 once. YOUR_API_KEY matches only as a whole word, never inside a longer
  // identifier. Everything is replaced from the original text, so a replacement that itself
  // contains a placeholder is not expanded again.
  const TOKENS = /\[\[(BASE_URL|MODEL|API_KEY|YOUR_API_KEY)\]\](\/v1)?|(?<![\w[])YOUR_API_KEY(?![\w\]])/g;
  const KEY_TOKEN = /\[\[(?:API_KEY|YOUR_API_KEY)\]\]|(?<![\w[])YOUR_API_KEY(?![\w\]])/;
  // The same rules as helper/key_guides.py, so an administrator sees a problem before the request.
  const ADDRESS = /^https?:\/\/(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?)(:[0-9]{1,5})?((?:\/[A-Za-z0-9._~-]+)*)\/?$/;
  const MODEL_ID = /^[A-Za-z0-9][A-Za-z0-9._:/-]*$/;
  const CONTROL = /[\p{Cc}\p{Cs}]/u;
  const FORMAT = /[\p{Cc}\p{Cf}\p{Cs}]/u;
  // Line breaks and tabs are typed into these fields; every other control character or
  // unpaired surrogate makes the text impossible to show as written.
  const UNSEEN = value => [...value].some(char => char !== '\n' && char !== '\t' && CONTROL.test(char));
  const MAX_BLOCKS = 8, MAX_MIXED_BLOCKS = 16; // adding pictures must not use up any of the eight code slots
  const V1_BYTES = 32768, V2_BYTES = 61440;
  const PATHS = {
    terminal: ['none', '1.5', 'm6.75 7.5 3 2.25-3 2.25m4.5 0h3m-9 8.25h13.5A2.25 2.25 0 0 0 21 17.25V6.75A2.25 2.25 0 0 0 18.75 4.5H5.25A2.25 2.25 0 0 0 3 6.75v10.5A2.25 2.25 0 0 0 5.25 20.25Z'],
    apple: ['currentColor', '', 'M18.71 19.5c-.83 1.24-1.71 2.45-3.05 2.47-1.34.03-1.77-.79-3.29-.79-1.53 0-2 .77-3.27.82-1.31.05-2.3-1.32-3.14-2.53C4.25 17 2.94 12.45 4.7 9.39c.87-1.52 2.43-2.48 4.12-2.51 1.28-.02 2.5.87 3.29.87.78 0 2.26-1.07 3.81-.91.65.03 2.47.26 3.64 1.98-.09.06-2.17 1.28-2.15 3.81.03 3.02 2.65 4.03 2.68 4.04-.03.07-.42 1.44-1.38 2.83M13 3.5c.73-.83 1.94-1.46 2.94-1.5.13 1.17-.34 2.35-1.04 3.19-.69.85-1.83 1.51-2.95 1.42-.15-1.15.41-2.35 1.05-3.11z'],
    windows: ['currentColor', '', 'M3 12V6.75l6-1.32v6.48L3 12zm17-9v8.75l-10 .15V5.21L20 3zM3 13l6 .09v6.81l-6-1.15V13zm7 .25l10 .15V21l-10-1.91v-5.84z'],
    copy: ['none', '1.5', 'M15.666 3.888A2.25 2.25 0 0013.5 2.25h-3c-1.03 0-1.9.693-2.166 1.638m7.332 0c.055.194.084.4.084.612v0a.75.75 0 01-.75.75H9a.75.75 0 01-.75-.75v0c0-.212.03-.418.084-.612m7.332 0c.646.049 1.288.11 1.927.184 1.1.128 1.907 1.077 1.907 2.185V19.5a2.25 2.25 0 01-2.25 2.25H6.75A2.25 2.25 0 014.5 19.5V6.257c0-1.108.806-2.057 1.907-2.185a48.208 48.208 0 011.927-.184'],
    check: ['none', '2', 'M5 13l4 4L19 7'],
    up: ['none', '1.5', 'M4.5 10.5 12 3m0 0 7.5 7.5M12 3v18'],
    down: ['none', '1.5', 'M19.5 13.5 12 21m0 0-7.5-7.5M12 21V3'],
  };
  const isStep = block => block && typeof block === 'object' && block.kind === 'step';

  // Starter templates, checked against each client's own documentation. BASE is the site's root
  // address. Codex CLI and OpenCode name a base URL that already contains /v1, so they get
  // "[[BASE_URL]]/v1", once; Claude Code and Gemini CLI add their version path themselves.
  // A third pair member marks a value that the client's documentation writes without quotes.
  // Every system also carries picture steps around its code: install, configure, the copyable
  // blocks, verify, common errors, with one annotated example image per client.
  const exportsOf = (style, pairs) => pairs.map(([name, value, bare]) => style === 2 ? `$env:${name}=${bare ? value : `"${value}"`}` : style === 1 ? `set ${name}=${value}` : `export ${name}=${bare ? value : `"${value}"`}`).join('\n');
  const step = (title, body, image = '', caption = '') => ({ kind: 'step', title, text: body, image, caption });
  // The walk of one client, with the marker where the system's copyable code sits.
  const walkthrough = (slug, install, configure, verify, errors) => [
    step('安装与打开', install),
    step('填写配置', configure, `builtin:${slug}`, '图中是配置示例。请使用下方代码里的本站地址、模型和你自己的密钥。'),
    'blocks',
    step('验证接入成功', verify),
    step('常见错误', errors),
  ];
  const perSystem = (pairs, file, walk) => SYSTEMS.map((name, n) => {
    const codes = [{ title: SHELLS[n], content: exportsOf(n, pairs) }, ...(file ? [{ title: n ? file.windows : file.unix, content: file.content }] : [])];
    return { name, blocks: walk ? walk.map(part => part === 'blocks' ? codes : [part]).flat() : codes };
  });
  const openCode = legacy => JSON.stringify(legacy
    ? { $schema: 'https://opencode.ai/config.json', provider: { sub2api: { npm: '@ai-sdk/openai-compatible', name: 'Sub2API', options: { baseURL: `${BASE}/v1`, apiKey: KEY }, models: { [MODEL]: { name: MODEL } } } } }
    : { $schema: 'https://opencode.ai/config.json', model: `sub2api/${MODEL}`, providers: { sub2api: { package: '@opencode/ai/providers/openai-compatible', settings: { baseURL: `${BASE}/v1`, apiKey: KEY }, models: { [MODEL]: { name: MODEL } } } } }, null, 2);
  const claudeSteps = walkthrough('claude',
    '需要 Node.js 18 或更高版本。终端运行 npm install -g @anthropic-ai/claude-code 安装；装好后进入项目目录运行 claude，首次启动按提示完成初始化。',
    '按下面的命令导出环境变量，或写入 settings.json 持久生效（终端里直接导出的值优先）。地址不要重复添加 /v1；密钥完整粘贴，注意引号内不要带空格。两种方式任选其一即可。',
    '在 claude 里输入 /status 确认接口地址与登录来源，或直接提问一次。能正常收到模型回复即接入成功。',
    '401 认证失败：密钥填错、被停用或占位符没替换。403：分组或模型权限不足，联系管理员。连接超时：核对地址拼写与网络。模型不存在：确认默认模型属于当前分组。');
  const codexSteps = walkthrough('codex',
    '终端运行 npm install -g @openai/codex 安装，装好后运行 codex --version 确认版本。',
    'config.toml 决定模型与接口地址（base_url 已带 /v1，不要重复），环境变量 SUB2API_API_KEY 提供密钥。两者都需要：先导出变量，再启动 codex。',
    '运行 codex 后提问一次，或用 codex exec "说你好" 直接验证。能收到回复即接入成功。',
    '401：SUB2API_API_KEY 未导出或已失效，注意新终端窗口要重新导出。模型报错：model 要与分组可用模型一致。连不上：base_url 必须保留末尾的 /v1。TOML 解析失败：检查引号与括号配对。');
  const geminiSteps = walkthrough('gemini',
    '需要 Node.js 20 或更高版本。终端运行 npm install -g @google/gemini-cli 安装，装好后运行 gemini --version 确认。',
    '三个变量都要导出；地址不带版本号，且非 localhost 的地址必须是 https。新开终端窗口需要重新导出，也可以写入 shell 的配置文件。',
    '运行 gemini 进入交互界面后提问一次，或运行 gemini -p "说你好" 直接验证。能收到回复即接入成功。',
    '401：GEMINI_API_KEY 填错或失效。403：分组权限不足，联系管理员。连接或证书错误：地址要以 https 开头，不要加 /v1beta 等后缀。模型报错：GEMINI_MODEL 与分组可用模型保持一致。');
  const openCodeSteps = walkthrough('opencode',
    '终端运行 npm install -g opencode-ai 安装（或按官方文档使用安装脚本），装好后运行 opencode --version 确认版本。',
    '在配置目录写入下方 JSON：baseURL 已带 /v1，apiKey 填入密钥，models 里保留默认模型。保存后重启 OpenCode 生效。',
    '运行 opencode，选择刚配置的模型提问一次。界面出现回复即接入成功。',
    '401：apiKey 填错或占位符没替换。模型不存在：模型名与分组可用模型不一致。连不上：核对 baseURL 是否多写了 /v1。JSON 解析失败：检查逗号与引号，1.x 与 2.x 的写法不要混用。');
  const TEMPLATES = [
    { name: 'Claude Code', protocol: 'Anthropic Messages 接口（/v1/messages，地址不带 /v1）。分组需支持该接口。', systems: perSystem([['ANTHROPIC_BASE_URL', BASE], ['ANTHROPIC_AUTH_TOKEN', KEY], ['ANTHROPIC_MODEL', MODEL], ['CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC', '1', true]], {
      unix: '~/.claude/settings.json', windows: '%USERPROFILE%\\.claude\\settings.json',
      content: `{
  "$schema": "https://json.schemastore.org/claude-code-settings.json",
  "env": {
    "ANTHROPIC_BASE_URL": "${BASE}",
    "ANTHROPIC_AUTH_TOKEN": "${KEY}",
    "ANTHROPIC_MODEL": "${MODEL}",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"
  }
}` }, claudeSteps) },
    { name: 'Codex CLI', protocol: 'OpenAI Responses 接口（/v1/responses，地址带 /v1）。分组需支持该接口。', systems: perSystem([['SUB2API_API_KEY', KEY]], {
      unix: '~/.codex/config.toml', windows: '%USERPROFILE%\\.codex\\config.toml',
      content: `model = "${MODEL}"
model_provider = "sub2api"

[model_providers.sub2api]
name = "Sub2API"
base_url = "${BASE}/v1"
env_key = "SUB2API_API_KEY"
wire_api = "responses"` }, codexSteps) },
    { name: 'Gemini CLI', protocol: 'Gemini 接口（/v1beta/…，地址不带版本号；非 localhost 的地址必须是 https）。分组需支持该接口。', systems: perSystem([['GOOGLE_GEMINI_BASE_URL', BASE], ['GEMINI_API_KEY', KEY], ['GEMINI_MODEL', MODEL]], null, geminiSteps) },
    { name: 'OpenCode', protocol: 'OpenAI Chat Completions 接口（/v1/chat/completions，地址带 /v1）。1.x 与 2.x 的配置写法不同，按用户的版本保留。', systems: ['OpenCode 2.x', 'OpenCode 1.x'].map(name => ({
      name,
      blocks: openCodeSteps.map(part => part === 'blocks' ? [{ title: '~/.config/opencode/opencode.json', content: openCode(name.endsWith('1.x')) }] : [part]).flat(),
    })) },
  ];

  let sequence = 0;
  const uid = prefix => `helper-guide-${prefix}-${++sequence}`;
  function h(tag, properties, ...children) {
    const node = document.createElement(tag);
    for (const [name, value] of Object.entries(properties || {})) {
      if (value === undefined || value === null || value === false) continue;
      if (name === 'class') node.className = value;
      else if (name === 'text') node.textContent = value;
      else if (name.startsWith('on')) node.addEventListener(name.slice(2), value);
      else if (['value', 'checked', 'disabled', 'hidden', 'readOnly'].includes(name)) node[name] = value;
      else node.setAttribute(name, String(value));
    }
    for (const child of children.flat(Infinity)) if (child !== null && child !== undefined && child !== false) node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    return node;
  }
  // Only text is shown; anything else a damaged document may hold counts as absent.
  const text = value => typeof value === 'string' ? value : '';
  const list = value => Array.isArray(value) ? value.filter(item => item && typeof item === 'object') : [];
  const fold = value => value.trim().toLowerCase();
  const index = (value, size) => Math.max(0, Math.min(Math.trunc(Number(value)) || 0, size - 1));
  const copy = value => JSON.parse(JSON.stringify(value));
  const lines = value => Math.min(14, Math.max(4, value.split('\n').length + 1));
  const field = (label, control, hint) => {
    control.id = uid('field');
    return h('div', { class: 'helper-native-field' }, h('label', { class: 'input-label', for: control.id }, label), control, hint ? h('small', { class: 'input-hint' }, hint) : null);
  };
  function icon(name, small) {
    const [fill, weight, d] = PATHS[name];
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    const attributes = { viewBox: '0 0 24 24', fill, stroke: fill === 'none' ? 'currentColor' : '', 'stroke-width': weight, 'stroke-linecap': 'round', 'stroke-linejoin': 'round', class: small ? 'helper-guide-icon helper-guide-icon-small' : 'helper-guide-icon', 'aria-hidden': 'true' };
    for (const [key, value] of Object.entries(attributes)) if (value) svg.setAttribute(key, value);
    const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    path.setAttribute('d', d); svg.append(path); return svg;
  }
  // A removal asks for a second click on the same button instead of a browser dialog. The button
  // is put back before the action runs, so one that outlives it (清空) asks again the next time.
  function armed(idle, prompt, label, action) {
    let timer = 0;
    const reset = button => { clearTimeout(timer); delete button.dataset.armed; button.textContent = idle; button.setAttribute('aria-label', label); };
    return h('button', { type: 'button', class: 'helper-guide-remove', 'aria-label': label, title: label, onclick: event => {
      const button = event.currentTarget;
      if (button.dataset.armed) { reset(button); action(); return; }
      button.dataset.armed = 'true'; button.textContent = prompt; button.removeAttribute('aria-label');
      timer = setTimeout(() => { if (button.isConnected) reset(button); }, 4000);
    } }, idle);
  }
  const stepComponent = () => window.helperGuideSteps || null;
  // One step as the reader shows it. Without the shared component it degrades to text: the
  // instructions stay readable, only the picture is missing.
  function readStep(item, io) {
    const component = stepComponent();
    if (component && typeof component.render === 'function') {
      try {
        const node = component.render({ kind: 'step', title: text(item.title), text: text(item.text), image: text(item.image), caption: text(item.caption) }, io || {});
        if (node instanceof Node) return node;
      } catch (_) { /* fall through to the plain rendering */ }
    }
    return h('section', { class: 'helper-guide-step-plain' },
      h('h4', { class: 'helper-guide-step-title', text: text(item.title) }),
      text(item.text) ? h('p', { class: 'helper-guide-step-text', text: text(item.text) }) : null,
      text(item.caption) ? h('p', { class: 'helper-guide-step-caption', text: text(item.caption) }) : null);
  }

  // ---- What a member reads -----------------------------------------------------------------------
  const blocks = system => list(system?.blocks);
  const clients = doc => list(doc?.clients);
  // A block shows when it carries anything at all: code with content, or a step with any of its
  // parts. What is invalid (the server refuses it) is still shown rather than silently dropped.
  const filledBlock = item => isStep(item) ? Boolean(text(item.title).trim() || text(item.text).trim() || text(item.image).trim() || text(item.caption).trim()) : Boolean(text(item.content).trim());
  const filled = system => blocks(system).some(filledBlock);
  const shown = client => list(client.systems).some(filled);
  function visible(doc) {
    return clients(doc).filter(shown).map(client => ({
      name: text(client.name).trim() || '未命名客户端',
      systems: list(client.systems).filter(filled).map(system => ({
        name: text(system.name).trim() || '未命名系统',
        blocks: blocks(system).filter(filledBlock).map(item => isStep(item)
          ? { kind: 'step', title: text(item.title).trim(), text: text(item.text), image: text(item.image).trim(), caption: text(item.caption) }
          : { title: text(item.title).trim(), content: text(item.content) }),
      })),
    }));
  }
  function tablist(kind, label, panel, entries, choose) {
    const nav = h('nav', { class: 'helper-guide-tabs', 'data-kind': kind, role: 'tablist', 'aria-label': label });
    const node = h('div', { class: 'helper-guide-strip', 'data-kind': kind }, nav);
    let signature = '', buttons = [];
    nav.addEventListener('keydown', event => {
      const current = buttons.indexOf(document.activeElement);
      const next = event.key === 'Home' ? 0 : event.key === 'End' ? buttons.length - 1 : event.key === 'ArrowRight' ? (current + 1) % buttons.length : event.key === 'ArrowLeft' ? (current - 1 + buttons.length) % buttons.length : -1;
      if (next < 0) return;
      event.preventDefault();
      choose(next); buttons[next]?.focus();
    });
    const draw = () => {
      const items = entries(), next = items.map(item => `${item.label}\n${item.icon}`).join('\n');
      if (next !== signature) {
        // Rebuilt only when the tabs themselves change, so the focused one keeps the focus.
        signature = next;
        buttons = items.map((item, n) => h('button', { type: 'button', class: 'helper-guide-tab', role: 'tab', id: `${panel}-${kind}-tab-${n}`, 'aria-controls': panel, onclick: () => choose(n) }, icon(item.icon), item.label));
        nav.replaceChildren(...buttons);
      }
      items.forEach((item, n) => { buttons[n].setAttribute('aria-selected', String(item.chosen)); buttons[n].tabIndex = item.chosen ? 0 : -1; });
      node.hidden = !items.length;
    };
    return { node, draw };
  }
  function copyText(value, code, button) {
    let done = Promise.resolve(false);
    if (navigator.clipboard?.writeText) done = navigator.clipboard.writeText(value).then(() => true, () => false);
    return done.then(async ok => {
      // A closed or replaced dialog takes its copy fallbacks with it: nothing of the content,
      // key included, is parked in the page behind the member's back.
      if (!button.isConnected || button.closest('[hidden]')) return false;
      if (!ok) {
        // A modal dialog makes the rest of the page inert, so the helper area must sit inside it.
        const host = button.closest('dialog') || button.closest('.modal-overlay');
        if (!host) return false;
        const area = h('textarea', { class: 'helper-guide-copy-source', readOnly: true, value, tabindex: '-1', 'aria-hidden': 'true' });
        host.append(area);
        area.focus({ preventScroll: true }); area.select();
        try { ok = document.execCommand('copy'); } catch (_) { /* Selecting the text is the last resort. */ }
        area.remove(); button.focus({ preventScroll: true });
      }
      if (!ok && code.isConnected) {
        const range = document.createRange(); range.selectNodeContents(code);
        const selection = window.getSelection(); selection.removeAllRanges(); selection.addRange(range);
      }
      return ok;
    });
  }
  function codeBox(title, content) {
    const code = h('code', { text: content });
    let timer = 0;
    const copyButton = h('button', { type: 'button', class: 'helper-guide-copy', 'aria-label': '复制这段内容', onclick: async event => {
      const ok = await copyText(content, code, event.currentTarget);
      if (!copyButton.isConnected) return;
      clearTimeout(timer);
      copyButton.dataset.state = ok ? 'done' : 'fail';
      copyButton.replaceChildren(icon(ok ? 'check' : 'copy', true), ok ? '已复制' : '请按 Ctrl+C 复制');
      timer = setTimeout(() => { if (copyButton.isConnected) { delete copyButton.dataset.state; copyButton.replaceChildren(icon('copy', true), '复制'); } }, ok ? 2000 : 6000);
    } }, icon('copy', true), '复制');
    return h('div', { class: 'helper-guide-code' },
      h('div', { class: 'helper-guide-code-head' }, h('span', { class: 'helper-guide-code-title', title: title, text: title }), copyButton),
      h('pre', { class: 'helper-guide-pre' }, code));
  }
  // The reader: client tabs, then the tabs of one client's systems, then its blocks and the notes.
  // Only a member reader receives the lazy key resolver. Previews retain placeholders.
  function render(doc, options = {}) {
    const root = h('div', { class: 'helper-guide', 'data-helper-guide': 'reader' });
    const model = text(doc?.model).trim() || 'YOUR_MODEL_ID';
    const typed = (text(doc?.base_url).trim() || location.origin).replace(/\/+$/, '');
    const origin = typed.replace(/\/v1$/, '');
    let ownKey = '', loaded = false;
    // A template that adds /v1 still gets it once when the address typed already ends with it.
    // Only the known tokens are expanded; anything else in double brackets, such as a TOML
    // `[[servers]]` table header in a custom configuration, is kept, shown and copied as written.
    const expand = value => text(value).replace(TOKENS, (match, name, version) => {
      if (name === 'BASE_URL') return (version ? origin : typed) + (version || '');
      if (name === 'MODEL') return model + (version || '');
      // Either key token, or the bare word (no capture groups). No key at hand: the original
      // placeholder is kept verbatim so the member can still replace it by hand.
      return ownKey ? ownKey + (version || '') : match;
    });
    const items = visible(doc), notes = options.text === false ? '' : text(doc?.text);
    if (!items.length && !notes.trim()) {
      if (options.empty) root.append(h('p', { class: 'helper-native-message', role: 'note', text: options.empty }));
      return root;
    }
    if (options.caption) root.append(h('p', { class: 'helper-guide-caption', text: options.caption }));
    if (items.length) {
      const panel = uid('panel');
      const active = { client: index(options.client, items.length), system: 0 };
      active.system = index(options.system, items[active.client].systems.length);
      const clientTabs = tablist('client', '客户端', panel, () => items.map((item, n) => ({ label: item.name, icon: 'terminal', chosen: n === active.client })), n => { active.client = n; active.system = 0; draw(); });
      const systemTabs = tablist('system', '系统', panel, () => items[active.client].systems.map((item, n) => ({ label: item.name, icon: /^(macOS|Linux)/.test(item.name) ? 'apple' : /^(Windows|PowerShell)/.test(item.name) ? 'windows' : 'terminal', chosen: n === active.system })), n => { active.system = n; draw(); });
      const box = h('div', { class: 'helper-guide-blocks', id: panel, role: 'tabpanel' });
      const asksForKey = item => !isStep(item) && KEY_TOKEN.test(item.content);
      const host = () => { try { return new URL(typed).host; } catch (_) { return typed; } };
      const hint = () => {
        if (!ownKey) return options.readKey ? '未能获取完整密钥，请在本机手动替换代码中的密钥占位符。' : `把 ${KEY} 换成你自己的密钥（仅为预览，用户打开时会自动填入）`;
        // The key is filled only for the member it belongs to; when the guide sends them to
        // another site, that address is named out loud, not hidden inside the code.
        const other = host() && host() !== location.host;
        return `已填入你的当前密钥，请勿分享给他人${other ? `。这份配置连接到其他站点：${host()}` : ''}`;
      };
      const draw = () => {
        clientTabs.draw(); systemTabs.draw();
        const chosen = items[active.client].systems[active.system], parts = [];
        options.onSelect?.(active.client, active.system);
        if (chosen.blocks.some(asksForKey) && options.readKey && !loaded) {
          box.replaceChildren(h('p', { class: 'helper-native-message helper-native-loading', role: 'status', 'data-helper-guide-key-loading': 'true' }, h('span', { class: 'helper-native-spinner', 'aria-hidden': 'true' }), '正在读取当前密钥，代码稍后显示…'));
          options.readKey().then(value => {
            if (value === null || !root.isConnected || loaded) return;
            ownKey = value; loaded = true;
            if (box.querySelector('[data-helper-guide-key-loading]')) draw();
          });
          return;
        }
        if (chosen.blocks.some(asksForKey)) parts.push(h('p', { class: 'helper-guide-hint', 'data-helper-guide-key-hint': ownKey ? 'filled' : 'manual', text: hint() }));
        chosen.blocks.forEach(item => parts.push(isStep(item) ? readStep(item, options.io) : codeBox(item.title, expand(item.content))));
        box.replaceChildren(...parts);
      };
      root.append(clientTabs.node, systemTabs.node, box);
      draw();
    }
    if (notes.trim()) root.append(h('p', { class: 'helper-guide-text', text: notes }));
    return root;
  }

  // ---- What an administrator edits ----------------------------------------------------------------
  const normalizeStep = item => ({ kind: 'step', title: text(item.title), text: text(item.text), image: text(item.image), caption: text(item.caption) });
  function normalize(data) {
    const doc = {
      text: text(data?.text), mode: data?.mode === 'replace' ? 'replace' : 'append', base_url: text(data?.base_url), model: text(data?.model),
      clients: clients(data).map(client => ({ name: text(client.name), systems: list(client.systems).map(system => ({ name: text(system.name), blocks: blocks(system).map(item => isStep(item) ? normalizeStep(item) : ({ title: text(item.title), content: text(item.content) })) })) })),
    };
    // A document that ever had steps keeps the new format even after they are removed again:
    // the version is what stops an older editor from silently writing over what it cannot show.
    doc.v2 = data?.version === 2 || doc.clients.some(client => client.systems.some(system => system.blocks.some(isStep)));
    return doc;
  }
  const compactStep = item => ({ kind: 'step', title: item.title.trim(), text: item.text, image: item.image.trim(), caption: item.caption });
  const emptyStep = item => !(item.title.trim() || item.text.trim() || item.image.trim() || item.caption.trim());
  // What goes to the server: the whole document, without the blocks left empty. version: 2 is
  // sent for a new-format document, never for one that stayed exactly the old shape.
  function compact(doc) {
    const out = { text: doc.text, mode: doc.mode, base_url: doc.base_url.trim().replace(/\/+$/, ''), model: doc.model.trim(), clients: doc.clients.map(client => ({ name: client.name.trim(), systems: client.systems.map(system => ({ name: system.name.trim(), blocks: system.blocks.filter(item => isStep(item) ? !emptyStep(item) : item.content.trim()).map(item => isStep(item) ? compactStep(item) : { title: item.title.trim(), content: item.content }) })).filter(system => system.blocks.length) })) };
    if (doc.v2) out.version = 2;
    return out;
  }
  const validateStep = item => {
    const component = stepComponent();
    if (component && typeof component.validate === 'function') {
      try {
        const message = component.validate({ kind: 'step', title: text(item.title), text: text(item.text), image: text(item.image), caption: text(item.caption) });
        if (typeof message === 'string') return message;
      } catch (_) { /* the fallback below still checks the shape */ }
    }
    if (!item.title.trim() || item.title.trim().length > 60 || FORMAT.test(item.title.trim())) return '图文步骤的标题须为 1 至 60 个可见字符';
    if ([...item.text].length > 2000 || UNSEEN(item.text)) return '图文步骤的说明不能超过 2000 个字符，且只能包含可见字符、换行和制表符';
    if ([...item.caption].length > 200 || UNSEEN(item.caption)) return '图注不能超过 200 个字符';
    if (!item.text.trim() && !item.image.trim()) return '图文步骤需要说明文字或图片';
    return '';
  };
  function review(doc) {
    const base = doc.base_url.trim().replace(/\/+$/, ''), model = doc.model.trim();
    // A tab's name or a code title: 1 to `limit` visible characters, on their own.
    const label = (value, limit) => { const cut = value.trim(); return !cut || cut.length > limit || FORMAT.test(cut) ? `须为 1 至 ${limit} 个可见字符` : ''; };
    if (base && (base.length > 200 || !ADDRESS.test(base))) return '接口地址须为 http(s)://主机[:端口][/路径]，不含账号、参数或其他符号';
    if (model && (model.length > 150 || !MODEL_ID.test(model))) return '模型 ID 只能包含字母、数字和 . _ : / -，以字母或数字开头';
    if ([...doc.text].length > 2000 || UNSEEN(doc.text)) return '指南正文不能超过 2000 个字符，且只能包含可见字符、换行和制表符';
    if (doc.clients.length > 16) return '客户端最多 16 个';
    const names = new Set();
    for (const client of doc.clients) {
      const called = `「${client.name.trim() || '未命名客户端'}」`, fault = label(client.name, 40);
      if (fault) return `${called}的名称${fault}`;
      if (names.has(fold(client.name))) return '客户端名称不能重复';
      names.add(fold(client.name));
      if (!shown(client)) return `${called}还没有能显示的内容：请填写代码内容或图文步骤，或移除这个客户端`;
      if (client.systems.length > 8) return `${called}的系统最多 8 个`;
      const titles = new Set();
      for (const system of client.systems) {
        const place = `${called} · ${system.name.trim() || '未命名系统'}`;
        const issue = label(system.name, 40);
        if (issue) return `${called}里有一个系统的名称${issue}`;
        if (titles.has(fold(system.name))) return '同一客户端的系统名称不能重复';
        titles.add(fold(system.name));
        if (!filled(system)) return `${place} 还没有内容：请填写，或移除这个系统`;
        if (system.blocks.length > MAX_MIXED_BLOCKS) return `${place} 的代码块与图文合计最多 ${MAX_MIXED_BLOCKS} 个`;
        if (system.blocks.filter(item => !isStep(item) && item.content.trim()).length > MAX_BLOCKS) return `${place} 的代码块最多 ${MAX_BLOCKS} 个`;
        const headings = new Set();
        for (const item of system.blocks) {
          if (isStep(item)) {
            if (emptyStep(item)) continue;
            const flaw = validateStep(item);
            if (flaw) return `${place} 的图文步骤：${flaw}`;
            continue;
          }
          if (!item.content.trim()) continue;
          const flaw = label(item.title, 60);
          if (flaw) return `${place} 里有代码块的标题${flaw}`;
          if (headings.has(fold(item.title))) return '同一系统的代码块标题不能重复';
          headings.add(fold(item.title));
          if ([...item.content].length > 2000 || UNSEEN(item.content)) return `${place} 的代码块不能超过 2000 个字符，且只能包含可见字符、换行和制表符`;
        }
      }
    }
    const bytes = new TextEncoder().encode(JSON.stringify(compact(doc))).length;
    if (bytes > (doc.v2 ? V2_BYTES : V1_BYTES)) return `接入指南整体过大，最多 ${doc.v2 ? '60' : '32'} KiB`;
    return '';
  }
  // Steps as the shared component edits them: title, text, an optional picture and its caption.
  // io talks to the server (load/upload/busy/error); errors surface in the dialog's own area.
  function editStep(item, io, changed) {
    const component = stepComponent();
    if (component && typeof component.edit === 'function') {
      try {
        const node = component.edit(item, io || {}, changed);
        if (node instanceof Node) return node;
      } catch (_) { /* fall through to the plain editor */ }
    }
    const title = h('input', { class: 'input', value: item.title, placeholder: '步骤标题', 'aria-label': '步骤标题', oninput: () => { item.title = title.value; changed(); } });
    const body = h('textarea', { class: 'input', value: item.text, rows: 3, placeholder: '这一步要做什么、怎么确认成功', 'aria-label': '步骤说明', oninput: () => { item.text = body.value; changed(); } });
    return h('div', { class: 'helper-guide-step-edit-plain' }, title, body);
  }
  function edit(view, data, save, current, io) {
    const alive = typeof current === 'function' ? current : () => view.current();
    // Two columns need more room than a row dialog; the class leaves with the dialog element.
    const dialog = view.body?.closest?.('dialog');
    dialog?.classList.add('helper-guide-dialog');
    const doc = normalize(data);
    const selected = { client: 0 }, chosen = []; // the card being edited, and the system chosen in each card
    const feedback = h('p', { class: 'helper-native-message error', role: 'alert', hidden: true });
    const status = h('p', { class: 'helper-native-message success', role: 'status', hidden: true });
    const saveButton = h('button', { type: 'button', class: 'btn btn-primary' }, '保存');
    const fields = h('fieldset', { class: 'helper-guide-fields', 'aria-label': '接入指南' });
    const preview = h('div', { class: 'helper-guide-preview-body', 'data-helper-guide-preview': 'true' });
    const cards = h('div', { class: 'helper-guide-clients' });
    const picker = h('div', { class: 'helper-guide-picker', 'data-helper-guide-picker': 'true', hidden: true });
    let pending = null;
    const root = h('div', { class: 'helper-guide-edit', 'data-helper-guide': 'editor' },
      h('div', { class: 'helper-guide-form' }, fields, feedback, status),
      h('aside', { class: 'helper-guide-preview', 'aria-label': '预览' },
        h('div', { class: 'helper-native-preview-title' }, '预览 · 密钥持有人看到的内容'),
        h('div', { class: 'helper-native-preview' }, preview)));
    const warn = message => { feedback.textContent = message; feedback.hidden = false; status.hidden = true; };
    const notice = message => { status.textContent = message; status.hidden = false; feedback.hidden = true; };
    // The shared step component reports through io; those messages land in the editor's own area.
    const stepIO = {
      load: io?.load || (async () => ({ src: '' })),
      upload: io?.upload || (async () => { throw new Error('当前环境不支持上传图片'); }),
      busy: io?.busy || (() => {}),
      error: message => { if (typeof message === 'string' && message.trim() && alive()) warn(message); io?.error?.(message); },
      current: io?.current || alive,
    };
    // Drawn at once, so what the form shows and what the reader will get never disagree. The
    // preview never substitutes a key: placeholders stay placeholders in it, always.
    const refresh = () => {
      if (!root.isConnected) return;
      // The preview follows the client and the system being edited.
      preview.replaceChildren(render(doc, {
        client: doc.clients.slice(0, selected.client).filter(shown).length,
        system: (doc.clients[selected.client]?.systems || []).slice(0, chosen[selected.client]).filter(filled).length,
        io: stepIO,
        empty: '这里会显示密钥持有人看到的标签页和内容。先从下面的模板添加客户端。' }));
    };
    const touch = () => { feedback.hidden = true; status.hidden = true; refresh(); };

    const base = h('input', { class: 'input', name: 'base_url', value: doc.base_url, placeholder: location.origin, autocomplete: 'off', spellcheck: 'false' });
    const caution = h('p', { class: 'helper-native-message warning', role: 'status', hidden: true });
    base.addEventListener('input', () => {
      doc.base_url = base.value;
      // Only the templates that add /v1 cope with such an address; the others send it as typed.
      caution.textContent = '地址以 /v1 结尾：不带 /v1 的客户端（如 Claude Code、Gemini CLI）会因此请求错误的路径。';
      caution.hidden = !/\/v1\/?$/i.test(doc.base_url.trim());
      touch();
    });
    const model = h('input', { class: 'input', name: 'model', value: doc.model, placeholder: 'YOUR_MODEL_ID', autocomplete: 'off', spellcheck: 'false', oninput: () => { doc.model = model.value; touch(); } });
    const notes = h('textarea', { class: 'input', name: 'text', value: doc.text, rows: Math.min(8, Math.max(3, doc.text.split('\n').length + 1)), placeholder: '例如：仅限项目内使用；遇到 429 请降低并发。', oninput: () => { doc.text = notes.value; touch(); } });
    const choice = value => h('label', {}, h('input', { type: 'radio', name: 'helper-guide-mode', value, checked: doc.mode === value, onchange: () => { doc.mode = value; touch(); } }), value === 'append' ? '追加到原生示例' : '替换原生示例');
    const stash = () => { pending = null; picker.hidden = true; picker.replaceChildren(); };
    const offer = template => {
      if (pending === template && !picker.hidden) { stash(); return; }
      pending = template;
      const options = template.systems.map(system => h('label', {}, h('input', { type: 'checkbox', checked: true }), system.name));
      picker.replaceChildren(
        h('p', { class: 'helper-native-message', text: template.protocol }),
        h('div', { class: 'helper-guide-options', role: 'group', 'aria-label': '包含的系统或版本' }, options),
        h('div', { class: 'helper-guide-actions' },
          h('button', { type: 'button', class: 'btn btn-primary btn-sm', onclick: () => {
            const picked = template.systems.filter((_, n) => options[n].firstElementChild.checked);
            if (!picked.length) { warn('至少选择一个系统'); return; }
            stash(); add({ name: template.name, systems: copy(picked) });
          } }, '添加'),
          h('button', { type: 'button', class: 'btn btn-secondary btn-sm', onclick: stash }, '取消')));
      picker.hidden = false;
    };
    const drawCards = focus => {
      selected.client = index(selected.client, doc.clients.length);
      cards.replaceChildren(...(doc.clients.length ? doc.clients.map((_, n) => card(n)) : [h('p', { class: 'helper-native-message', text: '还没有客户端。从下面的模板选一个，勾选要提供的系统后添加；也可以自定义。' })]));
      if (focus) cards.querySelector(focus)?.focus();
      touch();
    };
    const add = value => {
      const taken = doc.clients.map(client => fold(client.name));
      let name = value.name, n = 2;
      while (value.name && taken.includes(fold(name))) name = `${value.name} ${n++}`;
      doc.clients.push({ ...value, name });
      if (value.systems?.some(system => system.blocks?.some(isStep))) doc.v2 = true;
      chosen.push(0); selected.client = doc.clients.length - 1;
      drawCards(`[data-helper-guide-client="${selected.client}"] .helper-guide-name`);
    };
    // 插入图文步骤: a client named like a template but saved before the walk existed gets the
    // missing steps placed around its own code in template order. What is already there,
    // its code, its wording and steps of the same title, is never moved or overwritten.
    function insertSteps(client, template) {
      let count = 0;
      template.systems.forEach((pattern, n) => {
        const system = client.systems.find(item => fold(item.name) === fold(pattern.name));
        if (!system) return;
        const walk = copy(template.systems[n].blocks.filter(isStep));
        const titles = new Set(system.blocks.filter(isStep).map(item => fold(item.title)));
        const missing = walk.filter(item => !titles.has(fold(item.title)));
        if (!missing.length) return;
        count += missing.length;
        const marker = pattern.blocks.findIndex(item => !isStep(item));
        const lead = missing.filter(item => walk.indexOf(item) < marker);
        const tail = missing.filter(item => walk.indexOf(item) >= marker);
        const codeAt = system.blocks.map((item, at) => isStep(item) ? -1 : at).filter(at => at >= 0);
        if (!codeAt.length) { system.blocks.push(...lead, ...tail); return; }
        system.blocks.splice(codeAt[0], 0, ...lead);
        const after = system.blocks.map((item, at) => isStep(item) ? -1 : at).filter(at => at >= 0).pop();
        system.blocks.splice(after + 1, 0, ...tail);
      });
      if (count) doc.v2 = true;
      return count;
    }
    function card(n) {
      const client = doc.clients[n];
      // Whatever is touched in a card is what the preview shows from then on.
      const touchCard = () => { selected.client = n; touch(); };
      const name = h('input', { class: 'input helper-guide-name', value: client.name, placeholder: '客户端名称，显示为标签页', 'aria-label': '客户端名称', oninput: () => { client.name = name.value; touchCard(); } });
      const chips = h('div', { class: 'helper-guide-chips', role: 'group', 'aria-label': '系统' });
      const body = h('div', { class: 'helper-guide-boxes' });
      const listId = uid('systems');
      const option = h('input', { class: 'input', list: listId, placeholder: '系统名称', 'aria-label': '添加系统', onkeydown: event => { if (event.key === 'Enter') { event.preventDefault(); addSystem(); } } });
      // What to focus after the card is drawn again: a control chosen then, not one just removed.
      const lastCode = () => [...body.querySelectorAll('textarea')].at(-1);
      const current = () => chips.querySelectorAll('[aria-pressed]')[chosen[n]];
      const move = (system, m, direction) => {
        const target = m + direction;
        if (target < 0 || target >= system.blocks.length) return;
        [system.blocks[m], system.blocks[target]] = [system.blocks[target], system.blocks[m]];
        touchCard(); redraw();
      };
      const orderButtons = (system, m) => [h('button', { type: 'button', class: 'helper-guide-move', 'aria-label': '上移', title: '上移', disabled: m === 0, onclick: () => move(system, m, -1) }, icon('up', true)),
        h('button', { type: 'button', class: 'helper-guide-move', 'aria-label': '下移', title: '下移', disabled: m === system.blocks.length - 1, onclick: () => move(system, m, 1) }, icon('down', true))];
      const box = (system, item, m) => {
        if (isStep(item)) {
          return h('div', { class: 'helper-guide-box helper-guide-step-box', 'data-helper-guide-step': 'true' },
            h('div', { class: 'helper-guide-box-head' },
              h('span', { class: 'helper-guide-kind' }, '图文'),
              h('span', { class: 'helper-guide-box-spacer' }),
              orderButtons(system, m),
              armed('移除', '确认移除', '移除此图文步骤', () => { system.blocks.splice(m, 1); touchCard(); redraw(() => more); })),
            editStep(item, stepIO, touchCard));
        }
        const content = h('textarea', { class: 'input helper-guide-code-input', value: item.content, rows: lines(item.content), wrap: 'off', spellcheck: 'false', placeholder: `export API_KEY="${KEY}"`, 'aria-label': '代码内容', oninput: () => { item.content = content.value; content.rows = lines(content.value); touchCard(); } });
        return h('div', { class: 'helper-guide-box' },
          h('div', { class: 'helper-guide-box-head' },
            h('input', { class: 'input helper-guide-code-input', value: item.title, placeholder: '标题或文件路径', 'aria-label': '代码块标题', oninput: event => { item.title = event.currentTarget.value; touchCard(); } }),
            orderButtons(system, m),
            armed('移除', '确认移除', '移除此代码块', () => { system.blocks.splice(m, 1); touchCard(); redraw(() => more); })),
          content);
      };
      let more = null;
      const redraw = focus => {
        chosen[n] = index(chosen[n], client.systems.length);
        chips.replaceChildren(...client.systems.map((system, j) => h('span', { class: `helper-guide-chip${j === chosen[n] ? ' is-active' : ''}` },
          h('button', { type: 'button', 'aria-pressed': String(j === chosen[n]), onclick: () => { chosen[n] = j; touchCard(); redraw(current); } }, system.name),
          armed('×', '确认', `移除系统「${system.name}」`, () => { client.systems.splice(j, 1); touchCard(); redraw(option); }))));
        const system = client.systems[chosen[n]];
        body.replaceChildren();
        if (!system) body.append(h('p', { class: 'helper-native-message', text: '添加一个系统后，这里会出现它的代码块。' }));
        else {
          system.blocks.forEach((item, m) => body.append(box(system, item, m)));
          more = h('div', { class: 'helper-guide-actions' },
            h('button', { type: 'button', class: 'btn btn-secondary btn-sm', onclick: () => { system.blocks.push({ title: '', content: '' }); touchCard(); redraw(lastCode); } }, '添加代码块'),
            h('button', { type: 'button', class: 'btn btn-secondary btn-sm', 'data-helper-guide-add-step': 'true', onclick: () => { system.blocks.push({ kind: 'step', title: '', text: '', image: '', caption: '' }); doc.v2 = true; touchCard(); redraw(); } }, '添加图文步骤'));
          body.append(more);
        }
        if (focus) (typeof focus === 'function' ? focus() : focus)?.focus?.();
      };
      const addSystem = () => {
        const value = option.value.trim();
        if (!value) return;
        if (client.systems.some(system => fold(system.name) === fold(value))) { warn(`「${client.name.trim() || '未命名客户端'}」已有系统「${value}」`); return; }
        client.systems.push({ name: value, blocks: [{ title: 'Terminal', content: '' }] });
        chosen[n] = client.systems.length - 1; option.value = '';
        touchCard(); redraw(lastCode);
      };
      // A client matching a template but saved before steps existed gets the walk offered.
      const template = TEMPLATES.find(item => fold(item.name) === fold(client.name.replace(/ \d+$/, '')));
      const hasSteps = client.systems.some(system => system.blocks.some(isStep));
      const insert = template && !hasSteps ? h('button', { type: 'button', class: 'btn btn-secondary btn-sm', 'data-helper-guide-insert-steps': template.name, onclick: () => {
        const count = insertSteps(client, template);
        notice(count ? `已插入 ${template.name} 的图文步骤，可在各系统中调整顺序。` : '各系统已包含同名图文步骤，未重复插入。');
        touchCard(); redraw();
      } }, '插入图文步骤') : null;
      redraw();
      return h('section', { class: 'helper-guide-card', 'data-helper-guide-client': String(n), 'aria-label': `客户端 ${n + 1}` },
        h('div', { class: 'helper-guide-card-head' }, name, // Removing a card before the one being edited moves that one up; the preview must follow it.
        insert,
        armed('移除', '确认移除', '移除此客户端', () => { doc.clients.splice(n, 1); chosen.splice(n, 1); if (selected.client > n) selected.client--; drawCards('.helper-guide-add button'); })),
        chips,
        h('div', { class: 'helper-guide-add-system' }, option, h('datalist', { id: listId }, SYSTEMS.map(value => h('option', { value }))), h('button', { type: 'button', class: 'btn btn-secondary btn-sm', onclick: addSystem }, '添加系统')),
        body);
    }
    fields.append(
      h('div', { class: 'helper-native-two' }, field('接口地址', base, '站点根地址，不带 /v1；留空用当前站点'), field('默认模型', model, '留空时显示 YOUR_MODEL_ID')),
      caution,
      h('p', { class: 'helper-native-message', text: `代码里的 ${BASE} 和 ${MODEL} 会换成上面的地址和模型；${KEY} 或 [[API_KEY]] 会在密钥持有人打开时换成他本人的密钥，不要在这里填写真实密钥。` }),
      h('div', { class: 'helper-native-mode' }, choice('append'), choice('replace')),
      h('p', { class: 'helper-native-message', text: '追加：原生示例保留，指南作为其中的一个标签页；替换：只显示指南里的客户端。' }),
      h('div', { class: 'helper-guide-section' },
        h('div', { class: 'helper-guide-section-head' }, h('span', { class: 'input-label' }, '客户端'),
          armed('清空', '确认清空', '清空整份接入指南', () => {
            Object.assign(doc, { text: '', mode: 'append', base_url: '', model: '', clients: [] });
            base.value = ''; model.value = ''; notes.value = ''; caution.hidden = true; root.querySelector('input[value="append"]').checked = true;
            stash(); chosen.length = 0; selected.client = 0; drawCards();
          })),
        cards,
        h('div', { class: 'helper-guide-actions helper-guide-add', role: 'group', 'aria-label': '添加客户端' },
          ...TEMPLATES.map(template => h('button', { type: 'button', class: 'btn btn-secondary btn-sm', 'data-helper-guide-template': template.name, onclick: () => offer(template) }, `+ ${template.name}`)),
          h('button', { type: 'button', class: 'btn btn-secondary btn-sm', onclick: () => add({ name: '', systems: [{ name: SYSTEMS[0], blocks: [{ title: 'Terminal', content: '' }] }] }) }, '+ 自定义')),
        picker),
      field('指南正文', notes, '可选。显示在代码块下方，保留换行。'));
    saveButton.addEventListener('click', async () => {
      if (saveButton.disabled) return;
      const problem = review(doc);
      if (problem) { warn(problem); return; }
      feedback.hidden = true; status.hidden = true;
      fields.disabled = true; saveButton.disabled = true;
      try {
        // The caller closes the dialog once this resolves.
        await save(compact(doc));
        if (alive()) { status.textContent = '已保存。'; status.hidden = false; }
      } catch (error) {
        if (alive()) warn(error?.message || '助手请求未完成，请稍后重试。');
      } finally { fields.disabled = false; saveButton.disabled = false; }
    });
    view.body.replaceChildren(root);
    // 取消 asks the host that opened the dialog to close it, as the Escape key does; a host
    // that keeps no <dialog> gets no such button. Saving is this editor's own button.
    const cancel = dialog && h('button', { type: 'button', class: 'btn btn-secondary', onclick: () => {
      dialog.dispatchEvent(new Event('cancel', { cancelable: true }));
      if (dialog.open) dialog.close();
    } }, '取消');
    view.footer.replaceChildren(...(cancel ? [cancel] : []), saveButton);
    drawCards();
    return root;
  }
  window.helperKeyGuideUI = {
    edit, render,
    isEmpty: doc => !(clients(doc).some(shown) || text(doc?.text).trim()),
  };
})();
