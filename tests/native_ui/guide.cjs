/* Group key guides. Runs from tests/native_ui/test.cjs against its fixture server: an administrator
 * edits a group's guide in the Helper dialog on the groups page, and a member meets that guide in
 * the official Use Key dialog that KeysView.vue opens. Every key, host, guide and model ID here is
 * synthetic. */
'use strict';
const assert = require('node:assert/strict');
const path = require('node:path');

module.exports = async function guide({ page, origin, directory, calls, api, keys, uploads }) {
  const KEY_MARK = 'synthetic-not-a-real-key'; // every key the fixture shows carries this
  const MEMBER = 88; // the user ID fixture-user-jwt authenticates as, as test.cjs answers it
  const SITE = 'https://gateway.fixture.invalid';
  const SYSTEMS = ['macOS / Linux', 'Windows CMD', 'PowerShell'], SHELLS = ['Terminal', 'Command Prompt', 'PowerShell'];
  const overlay = page.locator('body > div.modal-overlay');
  const admin = page.locator('dialog.helper-native-dialog');
  const tab = overlay.locator('[data-helper-guide-tab]');
  const host = overlay.locator('[data-helper-guide-content]');
  const note = overlay.locator('[data-helper-guide-note]');
  const picker = admin.locator('[data-helper-guide-picker]');
  const preview = admin.locator('[data-helper-guide-preview]');
  const useKey = id => page.locator(`tr[data-row-id="${id}"]`).getByRole('button', { name: '使用密钥', exact: true });
  const guideButton = id => page.locator(`tr[data-row-id="${id}"] [data-helper-native-action="groups"]`);
  const clientCard = n => admin.locator(`[data-helper-guide-client="${n}"]`);
  const guideOf = thing => /^\/_helper\/api\/native\/keys\/(\d+)\/key-guide$/.exec(new URL(thing.url()).pathname);
  const frames = () => page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
  const snapshot = () => page.evaluate(() => fixture.snapshot());
  const clipboard = () => page.evaluate(() => navigator.clipboard.readText());
  const sent = [], firstCall = calls.length;
  const onRequest = request => sent.push(`${request.method()} ${request.url()} ${request.postData() || ''}`);
  page.on('request', onRequest);

  // ---- The official dialog, opened by its own button -------------------------------------------
  const readFor = id => page.waitForResponse(response => guideOf(response)?.[1] === String(id));
  const settle = async pending => { await (await pending).finished(); await frames(); };
  // Opens the dialog without waiting for a guide read: some dialogs rightly get none.
  const clickKey = async id => { await useKey(id).click(); await overlay.waitFor(); await frames(); };
  const open = async id => { const read = readFor(id); await clickKey(id); await settle(read); return snapshot(); };
  const nativeClose = '.modal-header button[aria-label="Close modal"]';
  const closeNative = async (button = nativeClose) => { await overlay.locator(button).click(); await overlay.waitFor({ state: 'detached' }); };
  const as = (who, route) => page.evaluate(([who, route]) => { fixture.identity(who); fixture.route(route); }, [`fixture-${who}-jwt`, route]);
  // The owner asked for the guide at the second element of the dialog's body root, which
  // UseKeyModal.vue fills with its client tabs.
  const placed = () => page.evaluate(() => {
    const root = document.querySelector('body > div.modal-overlay > div > div.modal-body > div'), second = root?.querySelector(':scope > div:nth-child(2)');
    const nav = second?.querySelector(':scope > nav[aria-label="Client"]'), guideTab = root?.querySelector('[data-helper-guide-tab]'), content = root?.querySelector('[data-helper-guide-content]');
    const shown = el => !!el && el.getClientRects().length > 0 && !el.closest('[hidden], [aria-hidden="true"]');
    return {
      overlays: document.querySelectorAll('body > div.modal-overlay').length,
      clientTabs: !!nav,
      guideTabAmongClientTabs: !!guideTab && guideTab.parentElement === nav,
      guideTabLast: !!guideTab && nav.lastElementChild === guideTab,
      guideTabFirst: !!guideTab && nav.firstElementChild === guideTab,
      contentAfterClientTabs: !!content && content.previousElementSibling === second,
      contentShown: shown(content), clientTabsShown: shown(second),
    };
  });
  // What a guide shows: its tabs with the active ones, and the code blocks on screen.
  const shownGuide = (scope = host) => scope.evaluate(region => {
    const shown = el => el.getClientRects().length > 0 && !el.closest('[hidden], [aria-hidden="true"]');
    const label = node => node.textContent.trim();
    return {
      text: region.innerText,
      tabs: [...region.querySelectorAll('[role="tab"]')].filter(shown).map(node => ({ label: label(node), active: node.getAttribute('aria-selected') === 'true' })),
      blocks: [...region.querySelectorAll('pre')].filter(shown).map(pre => ({ title: label(pre.previousElementSibling?.querySelector('.helper-guide-code-title') || pre.previousElementChild || pre), content: pre.textContent })),
      copies: [...region.querySelectorAll('.helper-guide-copy')].filter(shown).map(label),
      elements: region.querySelectorAll('img, script, iframe, a[href], object, embed').length,
    };
  });
  const activeTabs = async (scope = host) => (await shownGuide(scope)).tabs.filter(item => item.active).map(item => item.label);
  const copy = async (index, expected) => {
    const button = host.locator('.helper-guide-copy').nth(index);
    await button.click();
    await page.waitForFunction(index => document.querySelectorAll('[data-helper-guide-content] .helper-guide-copy')[index]?.dataset.state === 'done', index);
    assert.equal(await button.innerText(), '已复制');
    assert.equal(await clipboard(), expected, 'copy gives the block exactly as shown');
  };
  const regionsShown = async () => Object.fromEntries(Object.entries((await snapshot()).regions).map(([name, region]) => [name, region.shown]));
  // After Vue drew the tutorial again: waits until the Helper hid that many official parts again.
  const folded = count => page.waitForFunction(count => document.querySelectorAll('[data-helper-guide-off]').length === count, count);

  // ---- The editor in the Helper dialog ---------------------------------------------------------
  const openEditor = async id => {
    const read = page.waitForResponse(response => new URL(response.url()).pathname === `/_helper/api/native/groups/${id}/key-guide` && response.request().method() === 'GET');
    await guideButton(id).click();
    await admin.locator('[data-helper-guide="editor"]').waitFor();
    await (await read).finished();
    await page.waitForFunction(() => document.querySelector('[data-helper-guide-preview]')?.textContent.trim().length > 0); // the preview is drawn
  };
  const addTemplate = async name => {
    await admin.locator(`[data-helper-guide-template="${name}"]`).click();
    await picker.waitFor();
    await picker.getByRole('button', { name: '添加', exact: true }).click();
    await picker.waitFor({ state: 'hidden' });
  };
  const save = async () => {
    const put = page.waitForResponse(response => /\/_helper\/api\/native\/groups\/\d+\/key-guide$/.test(new URL(response.url()).pathname) && response.request().method() === 'PUT');
    await admin.getByRole('button', { name: '保存', exact: true }).click();
    const response = await put;
    await response.finished(); await frames();
    return { status: response.status(), body: response.request().postDataJSON() };
  };
  const shape = body => body.clients.map(client => [client.name, client.systems.map(system => [system.name, system.blocks.map(item => item.kind === 'step' ? `step:${item.title}` : item.title)])]);
  // Every template's walk puts its picture steps around the copyable code in this order.
  const walk = files => ['step:安装与打开', 'step:填写配置', ...files, 'step:验证接入成功', 'step:常见错误'];
  const contentOf = (body, client, system, title) => body.clients.find(item => item.name === client).systems.find(item => item.name === system).blocks.find(item => item.title === title).content;
  // The same single-pass expansion key-guide-ui.js renders with: known tokens once, whole-word
  // bare key only, everything else in double brackets kept. key '' leaves the key placeholders.
  const expand = (content, model, key = '') => content.replace(/\[\[(BASE_URL|MODEL|API_KEY|YOUR_API_KEY)\]\](\/v1)?|(?<![\w[])YOUR_API_KEY(?![\w\]])/g, (match, name, version) => {
    if (name === 'BASE_URL') return SITE.replace(/\/v1$/, '') + (version || '');
    if (name === 'MODEL') return model + (version || '');
    return key ? key + (version || '') : match;
  });
  const expanded = (content, model) => expand(content, model);
  // A guide that fills the key in is drawn once when the read answers: the loading note goes.
  const keySettled = () => page.waitForFunction(() => {
    const region = document.querySelector('[data-helper-guide-content]');
    return !!region && !region.querySelector('[data-helper-guide-key-loading]') && !!region.querySelector('[data-helper-guide="reader"]');
  });

  const settings = `{\n  "anthropic.baseURL": "[[BASE_URL]]",\n  "anthropic.model": "[[MODEL]]"\n}`;
  // Group 4 is an Anthropic group: its official dialog offers Claude Code, Codex CLI and OpenCode.
  const added = {
    text: '本组可用 Cline 与 Crush；密钥在本机填写。', mode: 'append', base_url: SITE, model: 'claude-sonnet-4-6',
    clients: [
      { name: 'Cline', systems: [
        { name: 'macOS / Linux', blocks: [
          { title: 'Terminal', content: 'export ANTHROPIC_BASE_URL="[[BASE_URL]]"\nexport ANTHROPIC_AUTH_TOKEN="<在此填入你的 API 密钥>"' },
          { title: 'VS Code settings.json', content: settings }] },
        { name: 'Windows CMD', blocks: [{ title: 'Command Prompt', content: 'set ANTHROPIC_BASE_URL=[[BASE_URL]]\nset ANTHROPIC_AUTH_TOKEN=<your key>\nREM <img src=x onerror=alert(1)><script>alert(2)</script>' }] },
        { name: 'PowerShell', blocks: [
          { title: 'PowerShell', content: '$env:ANTHROPIC_BASE_URL="[[BASE_URL]]"\n$env:ANTHROPIC_AUTH_TOKEN="<在此填入你的 API 密钥>"\n$env:ANTHROPIC_MODEL="[[MODEL]]"\n# GUIDE-G4-PS' },
          { title: 'VS Code settings.json', content: settings }] },
      ] },
      { name: 'Crush', systems: [{ name: 'macOS / Linux', blocks: [{ title: 'crush.json', content: '{\n  "providers": {\n    "fixture": {\n      "baseURL": "[[BASE_URL]]/v1",\n      "apiKey": "<your key>",\n      "models": [{ "id": "[[MODEL]]" }]\n    }\n  }\n}\n# GUIDE-G4-CRUSH' }] }] },
    ],
  };
  const powershell = expanded(added.clients[0].systems[2].blocks[0].content, added.model);
  // Group 3 is a Gemini group: this guide takes the place of its official tutorial.
  const replaced = {
    text: '本组推荐 OpenCode 与 Gemini CLI。', mode: 'replace', base_url: SITE, model: 'gemini-2.5-pro',
    clients: [
      { name: 'OpenCode', systems: [{ name: 'opencode.json', blocks: [{ title: '~/.config/opencode/opencode.json', content: '{\n  "provider": {\n    "google": {\n      "options": { "baseURL": "[[BASE_URL]]/v1beta", "apiKey": "<your key>" },\n      "models": { "[[MODEL]]": { "name": "Gemini 2.5 Pro" } }\n    }\n  },\n  "_note": "GUIDE-G3-OPENCODE"\n}' }] }] },
      { name: 'Gemini CLI', systems: [
        { name: 'macOS / Linux', blocks: [{ title: 'Terminal', content: 'export GOOGLE_GEMINI_BASE_URL="[[BASE_URL]]"\nexport GEMINI_API_KEY="<your key>"\nexport GEMINI_MODEL="[[MODEL]]"  # GUIDE-G3-UNIX' }] },
        { name: 'Windows PowerShell', blocks: [{ title: 'PowerShell', content: '$env:GOOGLE_GEMINI_BASE_URL="[[BASE_URL]]"\n$env:GEMINI_API_KEY="<your key>"\n$env:GEMINI_MODEL="[[MODEL]]"  # GUIDE-G3-PS' }] },
      ] },
    ],
  };

  /* ---- A member clicks the official Use Key button ------------------------------------------- */
  await as('user', 'keys');
  await useKey(1).waitFor();
  assert.equal(await page.locator('.table-scroll-container [data-helper-native-action]').count(), 0, 'the key list gains no Helper button: a guide lives in the official dialog');
  const memberStart = calls.length;
  let view = await open(1);
  assert.equal(view.viaClick, true, 'the official button opened the dialog');
  assert.equal(await overlay.getAttribute('data-helper-guide'), null, 'no guide saved: the official dialog stays as Vue rendered it');
  assert.deepEqual(view.foreign, [], 'nothing is added to a dialog without a guide');
  assert.deepEqual([view.clients.map(c => c.label), view.files.map(f => f.path)], [['Gemini CLI', 'Codex CLI', 'OpenCode'], ['Terminal']]);
  assert.deepEqual(calls.slice(memberStart).map(c => [c.method, c.path, c.body, c.authorization]), [['GET', '/_helper/api/native/keys/1/key-guide', undefined, 'Bearer fixture-user-jwt']], 'a member asks for the guide of a key by its ID, with her own session');
  await closeNative();

  /* ---- An administrator builds a guide from a template, and the member reads it -------------- */
  await as('admin', 'groups');
  await guideButton(4).waitFor();
  await openEditor(4);
  assert.equal(await admin.locator('.modal-title').innerText(), '编辑接入指南 · 分组 #4');
  assert.deepEqual([await admin.locator('[data-helper-guide-client]').count(), await admin.locator('[data-helper-guide-template]').allTextContents()], [0, ['+ Claude Code', '+ Codex CLI', '+ Gemini CLI', '+ OpenCode']], 'an empty guide offers one template per client');
  assert.equal(await preview.innerText(), '这里会显示密钥持有人看到的标签页和内容。先从下面的模板添加客户端。');
  await admin.getByLabel('接口地址', { exact: true }).fill(SITE);
  await admin.getByLabel('默认模型', { exact: true }).fill('claude-sonnet-4-6');
  await admin.locator('[data-helper-guide-template="Claude Code"]').click();
  await picker.waitFor();
  assert.match(await picker.innerText(), /接口/, 'a template says which protocol the group must support');
  assert.deepEqual(await picker.locator('input[type="checkbox"]').evaluateAll(list => list.map(box => [box.closest('label').textContent.trim(), box.checked])), [['macOS / Linux', true], ['Windows CMD', true], ['PowerShell', true]], 'the systems to include can be chosen');
  await picker.getByRole('button', { name: '添加', exact: true }).click();
  await picker.waitFor({ state: 'hidden' });
  let card = clientCard(0);
  assert.deepEqual([await card.getByLabel('客户端名称', { exact: true }).inputValue(), await card.locator('.helper-guide-chip button[aria-pressed]').allTextContents(), await card.getByLabel('代码块标题', { exact: true }).evaluateAll(list => list.map(input => input.value))], ['Claude Code', SYSTEMS, ['Terminal', '~/.claude/settings.json']], 'the template arrives as a client with its systems and files');
  assert.equal(await card.locator('[data-helper-guide-step]').count(), 4, 'the first system also carries the template’s picture steps around its code');
  await card.getByLabel('客户端名称', { exact: true }).fill('Cline');
  await card.getByRole('button', { name: 'PowerShell', exact: true }).click();
  const edited = '$env:ANTHROPIC_BASE_URL="[[BASE_URL]]"\n$env:ANTHROPIC_AUTH_TOKEN="YOUR_API_KEY"\n$env:ANTHROPIC_MODEL="[[MODEL]]"\n# GUIDE-ADMIN-PS';
  await card.getByLabel('代码内容', { exact: true }).first().fill(edited);
  await frames();
  assert.deepEqual(await preview.locator('[role="tab"]').evaluateAll(list => list.map(item => [item.textContent.trim(), item.getAttribute('aria-selected')])), [['Cline', 'true'], ['macOS / Linux', 'false'], ['Windows CMD', 'false'], ['PowerShell', 'true']], 'the preview follows the client and the system being edited');
  assert.equal(await preview.locator('pre').first().innerText(), expanded(edited, 'claude-sonnet-4-6'), 'the preview shows the tokens replaced');
  assert.equal((await preview.innerText()).includes('把 YOUR_API_KEY 换成你自己的密钥'), true, 'the key stays a word for the member to replace by hand');
  await admin.getByLabel('默认模型', { exact: true }).fill('glm-4.7');
  await frames();
  assert.equal(await preview.locator('pre').first().innerText(), expanded(edited, 'glm-4.7'), 'changing the model changes the preview');
  assert.equal((await admin.innerText()).includes(KEY_MARK), false, 'no key is ever shown in the editor');
  await admin.screenshot({ path: path.join(directory, 'key-guide-editor.png') });
  let saved = await save();
  await admin.waitFor({ state: 'detached' });
  assert.equal(saved.status, 200);
  assert.deepEqual([saved.body.text, saved.body.mode, saved.body.base_url, saved.body.model], ['', 'append', SITE, 'glm-4.7'], 'the document is saved whole');
  assert.equal(saved.body.version, 2, 'a document whose template carries picture steps is marked version 2');
  assert.deepEqual(shape(saved.body), [['Cline', SYSTEMS.map((name, n) => [name, ['step:安装与打开', 'step:填写配置', SHELLS[n], n ? '%USERPROFILE%\\.claude\\settings.json' : '~/.claude/settings.json', 'step:验证接入成功', 'step:常见错误']])]], 'the walk steps sit around the code blocks of every system');
  assert.equal(contentOf(saved.body, 'Cline', 'PowerShell', 'PowerShell'), edited);
  const untouched = contentOf(saved.body, 'Cline', 'macOS / Linux', 'Terminal');
  assert.deepEqual([/\[\[BASE_URL\]\]/.test(untouched), /\[\[MODEL\]\]/.test(untouched), untouched.includes('YOUR_API_KEY'), untouched.includes(SITE), untouched.includes('glm-4.7')], [true, true, true, false, false], 'tokens are saved as written, never expanded');
  await as('user', 'keys');
  await open(2);
  assert.equal(await overlay.getAttribute('data-helper-guide'), 'tab', 'the member meets the saved guide in the official dialog');
  await tab.click(); await host.waitFor();
  await keySettled(); // activating the tab asks for the member's key; the filled guide is drawn once it answers
  await host.getByRole('tab', { name: 'PowerShell', exact: true }).click();
  assert.equal(await host.locator('[data-helper-guide-key-hint]').getAttribute('data-helper-guide-key-hint'), 'filled', 'the filled-in key is announced, not hidden');
  assert.equal((await host.innerText()).includes('已填入你的当前密钥，请勿分享给他人'), true);
  await copy(0, expand(edited, 'glm-4.7', keys.keyOf(2)));
  await closeNative();

  /* ---- append: a guide tab joins the official client tabs ------------------------------------- */
  api.guides.set(4, added);
  view = await open(2);
  assert.equal(await overlay.getAttribute('data-helper-guide'), 'tab'); assert.equal(await overlay.getAttribute('data-helper-guide-key'), '2');
  assert.deepEqual(await placed(), { overlays: 1, clientTabs: true, guideTabAmongClientTabs: true, guideTabLast: true, guideTabFirst: false, contentAfterClientTabs: true, contentShown: false, clientTabsShown: true }, 'the guide joins the client tabs of the same official dialog');
  assert.equal(await tab.innerText(), '接入指南'); assert.equal(await tab.getAttribute('aria-pressed'), 'false');
  assert.equal(await overlay.locator('[data-helper-guide-off]').count(), 0, 'an unopened guide leaves the official tutorial as it is');
  assert.deepEqual(view.clients.map(c => [c.label, c.active, c.shown]), [['Claude Code', true, true], ['Codex CLI', false, true], ['OpenCode', false, true]], 'the official tabs are still there');
  assert.deepEqual(view.files.map(f => f.path), ['Terminal', '~/.claude/settings.json']);
  assert.equal(await page.locator('dialog.helper-native-dialog').count(), 0, 'the guide is not a second dialog');
  await tab.click(); await host.waitFor();
  assert.equal(await tab.getAttribute('aria-pressed'), 'true');
  assert.deepEqual((await snapshot()).clients.map(c => c.active), [false, false, false], 'the guide tab takes over from the official tab');
  assert.deepEqual(await regionsShown(), { description: false, clients: true, shells: false, blocks: false, note: false }, 'only the client tabs stay while the guide is open');
  assert.equal(await overlay.locator('[data-helper-guide-off]').count(), 4);
  assert.equal((await placed()).contentShown, true);
  let shown = await shownGuide();
  assert.deepEqual(shown.tabs.map(t => t.label), ['Cline', 'Crush', 'macOS / Linux', 'Windows CMD', 'PowerShell']);
  assert.deepEqual(shown.tabs.filter(t => t.active).map(t => t.label), ['Cline', 'macOS / Linux'], 'the guide opens on its first client and system');
  assert.deepEqual(shown.blocks.map(b => b.title), ['Terminal', 'VS Code settings.json'], 'a system with two files shows two blocks');
  assert.equal(shown.text.includes(added.text), true, 'the notes show under the code');
  assert.equal(shown.text.includes(KEY_MARK), false, 'the key the official code shows never reaches the guide');
  await host.getByRole('tab', { name: 'macOS / Linux', exact: true }).focus();
  await page.keyboard.press('ArrowRight');
  assert.deepEqual(await activeTabs(), ['Cline', 'Windows CMD'], 'arrow keys move between systems');
  await host.getByRole('tab', { name: 'PowerShell', exact: true }).click();
  shown = await shownGuide();
  assert.deepEqual(shown.blocks.map(b => b.title), ['PowerShell', 'VS Code settings.json'], 'choosing a system shows its blocks');
  assert.equal(shown.blocks[0].content, powershell, 'the address and the model ID are substituted as saved');
  assert.deepEqual(shown.copies, ['复制', '复制'], 'every block has its own copy button');
  await page.evaluate(() => navigator.clipboard.writeText('stale clipboard text'));
  await copy(0, powershell);
  await copy(1, expanded(settings, added.model));
  await host.getByRole('tab', { name: 'Windows CMD', exact: true }).click();
  shown = await shownGuide();
  assert.equal(shown.text.includes('<img src=x onerror=alert(1)><script>alert(2)</script>'), true, 'markup in a block is shown as text');
  assert.equal(shown.elements, 0, 'nothing in a block becomes an element');
  await host.getByRole('tab', { name: 'Crush', exact: true }).click();
  shown = await shownGuide();
  assert.deepEqual([shown.tabs.map(t => t.label), shown.blocks.map(b => b.title)], [['Cline', 'Crush', 'macOS / Linux'], ['crush.json']], 'choosing a client shows its own systems');
  await page.screenshot({ path: path.join(directory, 'key-guide-appended.png'), fullPage: true });
  await page.evaluate(() => document.documentElement.classList.add('dark'));
  await page.screenshot({ path: path.join(directory, 'key-guide-appended-dark.png'), fullPage: true });
  await page.evaluate(() => document.documentElement.classList.remove('dark'));
  // Back to an official tab: the tutorial is handed back before Vue switches that tab.
  await overlay.getByRole('button', { name: 'Codex CLI', exact: true }).click();
  await host.waitFor({ state: 'hidden' });
  view = await snapshot();
  assert.deepEqual([view.files.map(f => f.path), view.shells.map(s => s.label)], [['Terminal', '~/.codex/config.toml'], ['macOS / Linux', 'Windows']], 'the official tab works as before');
  assert.deepEqual(await regionsShown(), { description: true, clients: true, shells: true, blocks: true, note: true }, 'the official tutorial is back, every part of it');
  assert.equal(await overlay.locator('[data-helper-guide-off]').count(), 0);
  assert.equal(await tab.getAttribute('aria-pressed'), 'false');
  assert.deepEqual([await tab.count(), await host.count(), await note.count()], [1, 1, 0], 'switching official tabs does not duplicate the guide');
  await tab.click(); await host.waitFor();
  assert.deepEqual([(await activeTabs()).length, await host.locator('pre').count()], [2, 1], 'the guide opens again where the member left it');
  // Vue draws the tutorial again with no click on a tab: the open guide stays, and what Vue drew anew goes behind it.
  await page.evaluate(() => fixture.show('OpenCode')); await folded(2);
  assert.deepEqual([(await snapshot()).regions.shells.mounted, await host.isVisible(), await tab.getAttribute('aria-pressed')], [false, true, 'true'], 'a tutorial drawn again is folded behind the open guide');
  await page.evaluate(() => fixture.show('Claude Code')); await folded(4);
  assert.deepEqual(await regionsShown(), { description: false, clients: true, shells: false, blocks: false, note: false }, 'what Vue drew back is hidden again');
  assert.equal((await placed()).contentAfterClientTabs, true);
  await closeNative();
  assert.equal(await page.locator('[data-helper-guide-tab], [data-helper-guide-content], [data-helper-guide-note]').count(), 0, 'closing the dialog removes the guide with it');
  await open(2);
  assert.equal(await tab.count(), 1, 'a dialog opened again gets one guide tab, not a second');
  await closeNative('.modal-footer button');
  assert.equal(await overlay.count(), 0, 'the official Close button closes the dialog');

  /* ---- The administrator edits a saved guide that replaces the official tutorial ------------- */
  await as('admin', 'groups');
  api.guides.set(3, replaced);
  await guideButton(3).waitFor();
  await openEditor(3);
  assert.deepEqual([await admin.getByLabel('接口地址', { exact: true }).inputValue(), await admin.getByLabel('默认模型', { exact: true }).inputValue(), await admin.locator('input[name="helper-guide-mode"][value="replace"]').isChecked(), await admin.getByLabel('指南正文', { exact: true }).inputValue()], [SITE, 'gemini-2.5-pro', true, replaced.text], 'the editor shows the saved document');
  assert.deepEqual(await admin.locator('.helper-guide-name').evaluateAll(list => list.map(input => input.value)), ['OpenCode', 'Gemini CLI'], 'every client has a card');
  assert.deepEqual(await activeTabs(preview), ['OpenCode', 'opencode.json'], 'the preview opens on the first client');
  await admin.getByLabel('默认模型', { exact: true }).fill('bad model!');
  let before = calls.length;
  await admin.getByRole('button', { name: '保存', exact: true }).click();
  await admin.getByRole('alert').filter({ hasText: '模型 ID' }).waitFor();
  assert.equal(calls.length, before, 'a mistake is caught in the editor, before any request');
  await admin.getByLabel('默认模型', { exact: true }).fill('gemini-3-pro-preview');
  await frames();
  assert.equal(await preview.locator('pre').first().innerText(), expanded(replaced.clients[0].systems[0].blocks[0].content, 'gemini-3-pro-preview'), 'the preview shows the new model');
  api.failWrite(500);
  await admin.getByRole('button', { name: '保存', exact: true }).click();
  await admin.getByRole('alert').filter({ hasText: '模拟保存失败' }).waitFor();
  assert.equal(await admin.getByLabel('默认模型', { exact: true }).inputValue(), 'gemini-3-pro-preview', 'a failed save keeps what was typed');
  assert.equal(await admin.locator('[data-helper-guide-client]').count(), 2);
  assert.deepEqual(api.guides.get(3), replaced, 'a failed save changes nothing');
  saved = await save();
  await admin.waitFor({ state: 'detached' });
  assert.deepEqual([saved.status, saved.body], [200, { ...replaced, model: 'gemini-3-pro-preview' }], 'a retry saves the edited document');

  /* ---- replace: the guide takes the place of the official tutorial ---------------------------- */
  await as('user', 'keys');
  view = await open(1);
  assert.equal(await overlay.getAttribute('data-helper-guide'), 'replace'); assert.equal(await overlay.getAttribute('data-helper-guide-key'), '1');
  assert.equal(await tab.count(), 0, 'a replacing guide adds no tab');
  assert.deepEqual(await overlay.evaluate(node => [node.getAttribute('role'), node.getAttribute('aria-modal'), document.getElementById(node.getAttribute('aria-labelledby'))?.textContent, node.querySelectorAll(':scope > div > .modal-header > button[aria-label="Close modal"], :scope > div > .modal-footer > div > button').length]), ['dialog', 'true', '使用 API 密钥', 2], 'the official shell of the dialog, its title and its two close buttons are as Vue made them');
  assert.deepEqual(await placed(), { overlays: 1, clientTabs: true, guideTabAmongClientTabs: false, guideTabLast: false, guideTabFirst: false, contentAfterClientTabs: true, contentShown: true, clientTabsShown: false }, 'the guide sits where the official tutorial was, inside the same dialog');
  assert.deepEqual(Object.fromEntries(Object.entries(view.regions).map(([name, region]) => [name, [region.mounted, region.shown, region.inModal]])), { description: [true, false, true], clients: [true, false, true], shells: [true, false, true], blocks: [true, false, true], note: [true, false, true] }, 'the official tutorial is hidden, not destroyed');
  shown = await shownGuide();
  assert.deepEqual(shown.tabs.map(t => t.label), ['OpenCode', 'Gemini CLI', 'opencode.json']);
  assert.equal(shown.text.includes(KEY_MARK), false);
  const dialogText = await overlay.innerText();
  assert.equal(dialogText.includes('使用 API 密钥'), true, 'the official title stays');
  for (const official of ['GEMINI_API_KEY', 'Codex CLI', 'gemini-2.0-flash', '如果你有 Gemini 3 权限可以填']) assert.equal(dialogText.includes(official), false, `the replaced tutorial no longer shows: ${official}`);
  await host.getByRole('tab', { name: 'Gemini CLI', exact: true }).click();
  await host.getByRole('tab', { name: 'Windows PowerShell', exact: true }).click();
  shown = await shownGuide();
  assert.equal(shown.blocks[0].content, expanded(replaced.clients[1].systems[1].blocks[0].content, 'gemini-3-pro-preview'));
  await copy(0, shown.blocks[0].content);
  await page.evaluate(() => fixture.show('OpenCode')); await folded(3); // Vue draws another official tutorial
  assert.deepEqual([(await snapshot()).regions.shells.mounted, await host.count(), await placed().then(p => [p.contentAfterClientTabs, p.contentShown])], [false, 1, [true, true]], 'a tutorial drawn again stays behind the guide that replaced it');
  await page.evaluate(() => fixture.show('Gemini CLI')); await folded(5);
  assert.deepEqual([Object.values((await snapshot()).regions).every(region => !region.shown), (await overlay.innerText()).includes(KEY_MARK)], [true, false], 'what Vue drew back is hidden again');
  await page.screenshot({ path: path.join(directory, 'key-guide-replaced.png'), fullPage: true });
  await closeNative();
  assert.equal(await page.locator('[data-helper-guide-content]').count(), 0);

  /* ---- A late reply never lands in another dialog --------------------------------------------- */
  // Each read is held by the fixture server until the test lets it go, in the order the test chooses.
  const arrived = async id => {
    for (let n = 0; n < 400 && !api.parkedCount(id); n++) await new Promise(done => setTimeout(done, 5));
    assert.ok(api.parkedCount(id), `the guide read for key ${id} reached the server`);
  };
  api.hold.add('1'); api.hold.add('2');
  let first = readFor(1), second = readFor(2);
  await clickKey(1); await arrived(1); // A's read is held
  await closeNative(); // A closes while its reply is still held
  await clickKey(2); await arrived(2);
  await api.release('2'); await settle(second);
  assert.equal(await overlay.getAttribute('data-helper-guide-key'), '2');
  await tab.click(); await host.waitFor();
  assert.deepEqual(await activeTabs(), ['Cline', 'macOS / Linux'], "B's guide is in B's dialog");
  await api.release('1'); await settle(first); // A's reply arrives last
  assert.equal(await overlay.getAttribute('data-helper-guide-key'), '2');
  assert.deepEqual([await tab.count(), await host.count()], [1, 1]);
  assert.equal((await host.innerText()).includes('GUIDE-G3-OPENCODE'), false, "A's late reply does not reach B's dialog");
  await closeNative();
  api.hold.add('1');
  first = readFor(1);
  await clickKey(1); await arrived(1);
  await closeNative();
  await api.release('1'); await settle(first);
  assert.equal(await page.locator('[data-helper-guide-content], [data-helper-guide-tab], [data-helper-guide-note]').count(), 0, 'a reply for a closed dialog is dropped');
  api.hold.add('2');
  second = readFor(2);
  await clickKey(2); await arrived(2);
  await overlay.locator(nativeClose).click(); // the dialog is leaving, still in the document
  await api.release('2'); await settle(second);
  await overlay.waitFor({ state: 'detached' });
  assert.equal(await page.locator('[data-helper-guide-content], [data-helper-guide-tab], [data-helper-guide-note]').count(), 0, 'a guide that arrives while the dialog closes leaves with it');
  api.hold.clear();
  await open(2);
  assert.deepEqual([await tab.count(), await host.count()], [1, 1], 'the next dialog for the same key gets one guide');
  await closeNative();
  api.hold.add('1');
  first = readFor(1);
  await clickKey(1); await arrived(1);
  await page.evaluate(() => fixture.identity('fixture-admin-jwt')); // the session changed under the dialog
  await api.release('1'); await settle(first);
  assert.equal(await overlay.getAttribute('data-helper-guide'), null, 'a reply is not for a session other than the one that asked');
  await closeNative();
  await page.evaluate(() => fixture.identity('fixture-user-jwt'));
  api.hold.add('1');
  first = readFor(1);
  await clickKey(1); await arrived(1);
  const away = calls.length;
  await page.evaluate(() => fixture.route('users')); // the member leaves the key list
  await api.release('1'); await settle(first);
  await overlay.waitFor({ state: 'detached' });
  assert.equal(await page.locator('[data-helper-guide-content], [data-helper-guide-tab], [data-helper-guide-note]').count(), 0, 'leaving the page drops the pending guide');
  const back = calls.length; // what the user list asks for is that page's business, not the guide's
  api.hold.clear();
  await page.evaluate(() => fixture.route('keys')); await useKey(1).waitFor();

  /* ---- No guide, a failed read, a broken document: the official tutorial stays ---------------- */
  const intact = async label => {
    const state = await snapshot();
    assert.equal(await overlay.getAttribute('data-helper-guide'), null, `${label}: no guide is marked`);
    assert.deepEqual(state.foreign, [], `${label}: nothing is added`);
    assert.deepEqual(Object.values(state.regions).map(region => region.shown), [true, true, true, true, true], `${label}: the official tutorial is shown`);
    assert.equal(await overlay.locator('[data-helper-guide-off]').count(), 0, `${label}: the official tutorial is not touched`);
  };
  api.guides.delete(4);
  await open(2); await intact('a group without a guide');
  await overlay.getByRole('button', { name: 'OpenCode', exact: true }).click();
  assert.deepEqual((await snapshot()).files.map(f => f.path), ['opencode.json'], 'the official tabs work');
  await closeNative();
  api.guides.set(4, added);
  api.failRead(503);
  await open(2); await intact('a refused read');
  await overlay.getByRole('button', { name: 'Codex CLI', exact: true }).click();
  assert.equal((await snapshot()).files.length, 2);
  await closeNative();
  await page.route('**/_helper/api/native/keys/*/key-guide', route => route.abort('failed'));
  const failed = page.waitForEvent('requestfailed', { predicate: request => !!guideOf(request) });
  await useKey(2).click(); await overlay.waitFor(); await failed; await frames();
  await intact('a connection that failed');
  await closeNative();
  await page.unroute('**/_helper/api/native/keys/*/key-guide');
  for (const [label, answer] of [['a document of another shape', { text: 5, clients: 'none' }], ['an empty document', { text: '', mode: 'replace', base_url: SITE, model: 'x', clients: [] }]]) {
    api.answer(answer);
    await open(2); await intact(label);
    await closeNative();
  }
  // Notes alone are all the first version saved: they are shown ahead of the client tabs.
  api.guides.set(4, '旧版说明：请先安装 Claude Code。');
  await open(2);
  assert.equal(await overlay.getAttribute('data-helper-guide'), 'note');
  await note.waitFor();
  assert.equal(await note.innerText(), '旧版说明：请先安装 Claude Code。');
  assert.deepEqual(await page.evaluate(() => { const root = document.querySelector('body > div.modal-overlay > div > div.modal-body > div'), own = root.querySelector('[data-helper-guide-note]'); return [own.previousElementSibling.tagName, own.nextElementSibling.querySelector('nav')?.getAttribute('aria-label')]; }), ['P', 'Client'], 'notes follow the description');
  assert.equal(await overlay.locator('[data-helper-guide-off]').count(), 0);
  await overlay.getByRole('button', { name: 'Codex CLI', exact: true }).click();
  assert.equal((await snapshot()).files.length, 2, 'the official tabs still work over notes');
  await closeNative();
  api.guides.set(4, added);

  /* ---- The dialog must belong to a key the member really clicked ----------------------------- */
  const unasked = async (label, openIt) => {
    const count = calls.length;
    await openIt();
    await intact(label);
    assert.equal(calls.length, count, `${label}: no key is known, so no guide is asked for`);
    await closeNative();
  };
  await unasked('a dialog opened without a click on a key row', async () => { await page.evaluate(() => fixture.openUseKey(2)); await overlay.waitFor(); await frames(); });
  await unasked('a row whose ID is only its list position', async () => {
    await page.evaluate(() => { const row = document.querySelector('tr[data-row-id="2"]'); row.dataset.index = '2'; row.cells[1].textContent = '#99'; });
    await clickKey(2);
  });
  await page.evaluate(() => fixture.recycle(33));
  await open(33);
  assert.equal(calls.at(-1).path, '/_helper/api/native/keys/33/key-guide', 'a reused row is read at click time');
  assert.equal(await overlay.getAttribute('data-helper-guide-key'), '33');
  await closeNative();
  await page.evaluate(() => { fixture.recycle(1); fixture.decoy = true; });
  before = calls.length;
  await useKey(1).click(); // the official dialog and, as a test asks for it, one more at the same moment
  await page.locator('body > div.modal-overlay').first().waitFor();
  await frames();
  assert.equal(await page.locator('body > div.modal-overlay').count(), 2);
  assert.equal(calls.length, before, 'two dialogs opening at once: none is taken for the Use Key dialog');
  await page.evaluate(() => { fixture.decoy = false; });
  await page.keyboard.press('Escape'); // the other overlay covers the dialog, so Escape closes it
  await page.waitForFunction(() => document.querySelectorAll('body > div.modal-overlay').length === 0);
  await page.evaluate(() => { fixture.bind(7, null); fixture.rows([7]); });
  await useKey(7).click(); await overlay.waitFor(); await frames();
  assert.equal(calls.length, before, 'a key without a group opens the official warning, and no guide is asked for');
  assert.equal((await overlay.innerText()).includes('请先分配分组'), true);
  assert.deepEqual((await snapshot()).foreign, []);
  await closeNative();
  await page.evaluate(() => fixture.rows([1, 2]));

  /* ---- Every template, saved for a group and read by a member -------------------------------- */
  await as('admin', 'groups');
  await openEditor(5);
  await addTemplate('Gemini CLI');
  before = calls.length;
  await admin.getByRole('button', { name: '取消', exact: true }).click(); // 取消 leaves the way the Escape key does
  await admin.waitFor({ state: 'detached' });
  await frames();
  assert.equal(calls.slice(before).some(call => call.method === 'PUT'), false, 'cancelling the editor saves nothing');
  await openEditor(5);
  assert.equal(await admin.locator('[data-helper-guide-client]').count(), 0, 'what was not saved is gone');
  await admin.getByLabel('接口地址', { exact: true }).fill(SITE);
  await admin.getByLabel('默认模型', { exact: true }).fill('gpt-6.1-sol');
  for (const name of ['Claude Code', 'Codex CLI', 'Gemini CLI', 'OpenCode']) await addTemplate(name);
  await admin.locator('[data-helper-guide-template="OpenCode"]').click();
  await picker.waitFor();
  assert.deepEqual(await picker.locator('input[type="checkbox"]').evaluateAll(list => list.map(box => box.closest('label').textContent.trim())), ['OpenCode 2.x', 'OpenCode 1.x'], 'OpenCode offers both of its config styles');
  await picker.getByRole('button', { name: '取消', exact: true }).click();
  await picker.waitFor({ state: 'hidden' });
  await frames();
  assert.equal(await preview.locator('pre').first().evaluate((pre, site) => JSON.stringify(JSON.parse(pre.textContent)).includes(`"${site}/v1"`), SITE), true, 'the preview expands a template with the typed address');
  saved = await save();
  await admin.waitFor({ state: 'detached' });
  const opencode = '~/.config/opencode/opencode.json';
  const claude = SYSTEMS.map((name, n) => [name, walk([SHELLS[n], n ? '%USERPROFILE%\\.claude\\settings.json' : '~/.claude/settings.json'])]);
  const codex = SYSTEMS.map((name, n) => [name, walk([SHELLS[n], n ? '%USERPROFILE%\\.codex\\config.toml' : '~/.codex/config.toml'])]);
  assert.equal(saved.body.version, 2, 'every template carries picture steps, so the document is version 2');
  assert.deepEqual(shape(saved.body), [['Claude Code', claude], ['Codex CLI', codex], ['Gemini CLI', SYSTEMS.map((name, n) => [name, walk([SHELLS[n]])])], ['OpenCode', ['OpenCode 2.x', 'OpenCode 1.x'].map(name => [name, walk([opencode])])]], 'each template becomes a client with its systems, steps and files');
  // Templates are kept as written: the address, the model and a word in place of the key.
  const asWritten = content => [/\[\[BASE_URL\]\]/.test(content), /\[\[MODEL\]\]/.test(content), content.includes('YOUR_API_KEY'), content.includes(SITE)];
  assert.deepEqual(asWritten(contentOf(saved.body, 'Gemini CLI', 'macOS / Linux', 'Terminal')), [true, true, true, false]);
  assert.equal(contentOf(saved.body, 'Codex CLI', 'PowerShell', '%USERPROFILE%\\.codex\\config.toml').includes('[[BASE_URL]]/v1'), true, 'a client that adds /v1 itself gets the address with it');
  const two = contentOf(saved.body, 'OpenCode', 'OpenCode 2.x', opencode);
  assert.deepEqual([...asWritten(two), two.includes('[[BASE_URL]]/v1')], [true, true, true, false, true]);
  await as('user', 'keys');
  await page.evaluate(() => { fixture.bind(7, 5); fixture.rows([7]); }); // one key, bound to that group
  api.keyGroups.set(7, 5);
  await open(7);
  assert.equal(await overlay.getAttribute('data-helper-guide'), 'tab');
  await tab.click(); await host.waitFor();
  await keySettled();
  await host.getByRole('tab', { name: 'OpenCode', exact: true }).click();
  shown = await shownGuide();
  assert.deepEqual(shown.tabs.filter(t => t.active).map(t => t.label), ['OpenCode', 'OpenCode 2.x']);
  assert.deepEqual([shown.blocks[0].content.includes(`${SITE}/v1`), shown.blocks[0].content.includes('YOUR_API_KEY'), shown.blocks[0].content.includes(keys.keyOf(7))], [true, false, true], 'the member reads the template with the address in place and her own key filled in');
  await copy(0, shown.blocks[0].content);
  await closeNative();

  /* ---- The administrator turns an added guide into a replacing one, in the editor ------------- */
  const addedClients = saved.body.clients;
  await as('admin', 'groups');
  await openEditor(5);
  assert.equal(await admin.locator('input[name="helper-guide-mode"][value="append"]').isChecked(), true, 'the saved guide is added to the official tutorial');
  await admin.locator('input[name="helper-guide-mode"][value="replace"]').check();
  saved = await save();
  await admin.waitFor({ state: 'detached' });
  assert.deepEqual([saved.body.mode, saved.body.clients], ['replace', addedClients], 'choosing to replace keeps the clients and saves the other mode');
  await as('user', 'keys');
  await page.evaluate(() => { fixture.bind(7, 5); fixture.rows([7]); });
  await open(7);
  assert.equal(await overlay.getAttribute('data-helper-guide'), 'replace');
  assert.equal(await tab.count(), 0, 'no guide tab has to be opened first');
  assert.equal((await placed()).contentShown, true);
  await keySettled();
  assert.deepEqual(await activeTabs(), ['Claude Code', 'macOS / Linux'], 'the clients show as soon as the dialog opens');
  assert.equal((await host.innerText()).includes(keys.keyOf(7)), true, 'a replacing guide fills the key as soon as it opens');
  await closeNative();
  await open(7);
  await closeNative('.modal-footer button');
  assert.equal(await overlay.count(), 0, 'the official close buttons still close the dialog');
  await page.evaluate(() => { fixture.bind(7, null); fixture.rows([1, 2]); });

  /* ---- Withdrawing the guide brings the official tutorial back ------------------------------- */
  await as('admin', 'groups');
  await openEditor(4);
  await admin.locator('.helper-guide-section-head .helper-guide-remove').click();
  await admin.getByRole('button', { name: '确认清空', exact: true }).click();
  assert.equal(await admin.locator('[data-helper-guide-client]').count(), 0);
  saved = await save();
  await admin.waitFor({ state: 'detached' });
  assert.deepEqual(saved.body, { text: '', mode: 'append', base_url: '', model: '', clients: [] }, 'withdrawing sends an empty document');
  await as('user', 'keys');
  await open(2); await intact('a withdrawn guide');
  await closeNative();

  /* ---- Cards: the same dialog, with the guide tab first on a narrow screen -------------------- */
  api.guides.set(4, added);
  await page.setViewportSize({ width: 390, height: 844 });
  const cardKey = page.locator('.fixture-mobile-card').nth(1).getByRole('button', { name: '使用密钥', exact: true });
  await cardKey.waitFor();
  let read = readFor(2);
  await cardKey.click(); await overlay.waitFor(); await settle(read);
  assert.equal(await overlay.getAttribute('data-helper-guide'), 'tab');
  assert.deepEqual(await placed(), { overlays: 1, clientTabs: true, guideTabAmongClientTabs: true, guideTabLast: false, guideTabFirst: true, contentAfterClientTabs: true, contentShown: false, clientTabsShown: true }, 'on a narrow screen the guide tab comes first, where the strip need not scroll');
  await tab.click(); await host.waitFor();
  assert.deepEqual(await activeTabs(), ['Cline', 'macOS / Linux']);
  const box = await overlay.locator('.modal-content').boundingBox();
  assert(box.x >= 0 && box.width <= 390 && box.height <= 844, 'the dialog fits a phone screen');
  await page.screenshot({ path: path.join(directory, 'key-guide-mobile.png'), fullPage: true });
  await closeNative();
  await page.evaluate(() => fixture.mobileID(false));
  await unasked('a card without a visible ID', async () => { await cardKey.click(); await overlay.waitFor(); await frames(); });
  await page.evaluate(() => fixture.mobileID(true));
  await page.setViewportSize({ width: 1440, height: 1100 });
  await useKey(1).waitFor();

  /* ---- The preview follows whichever client and system the administrator is editing ---------- */
  await as('admin', 'groups');
  await openEditor(5);
  card = clientCard(2);
  await card.getByRole('button', { name: 'Windows CMD', exact: true }).click();
  await frames();
  assert.deepEqual(await activeTabs(preview), ['Gemini CLI', 'Windows CMD'], 'the preview follows the client being edited');
  await card.getByLabel('代码内容', { exact: true }).fill('set GEMINI_MODEL=gemini-3-pro-preview  # GUIDE-PREVIEW');
  await frames();
  assert.equal(await preview.locator('pre').first().innerText(), 'set GEMINI_MODEL=gemini-3-pro-preview  # GUIDE-PREVIEW', 'the preview shows what is being typed in that client');
  await admin.getByRole('button', { name: '取消', exact: true }).click();
  await admin.waitFor({ state: 'detached' });
  assert.equal(api.guides.get(5).clients[2].systems[1].blocks.find(item => item.kind !== 'step').content.includes('gemini-3-pro-preview'), false, 'the cancelled edit is not what was saved');

  /* ---- Picture steps in the editor: insert into an old client, reorder, validate, upload ------ */
  const keyReadFor = id => page.waitForResponse(response => new URL(response.url()).pathname === `/api/v1/keys/${id}`);
  const settledKey = async pending => { await (await pending).finished(); await frames(); };
  await as('admin', 'groups');
  api.guides.set(3, JSON.parse(JSON.stringify(replaced)));
  await openEditor(3);
  card = clientCard(1); // Gemini CLI, saved before the walk existed: not one picture step yet
  assert.equal(await card.locator('[data-helper-guide-step]').count(), 0);
  const insert = card.locator('[data-helper-guide-insert-steps]');
  assert.equal(await insert.count(), 1, 'a template-named client without steps is offered the walk');
  assert.equal(await insert.getAttribute('data-helper-guide-insert-steps'), 'Gemini CLI');
  await insert.click();
  await frames();
  assert.equal(await card.locator('[data-helper-guide-step]').count(), 4, 'the walk is inserted into the system whose name matches, never overwriting the code');
  assert.deepEqual(await card.evaluate(node => [...node.querySelectorAll('.helper-guide-boxes > .helper-guide-box')].map(box => box.dataset.helperGuideStep ? `step:${box.querySelector('.gh-step-edit input, .helper-guide-step-edit-plain input')?.value ?? ''}` : `code:${box.querySelector('input[aria-label="代码块标题"]')?.value ?? ''}`)), ['step:安装与打开', 'step:填写配置', 'code:Terminal', 'step:验证接入成功', 'step:常见错误'], 'the inserted steps sit around the system’s own code, in template order');
  saved = await save();
  await admin.waitFor({ state: 'detached' });
  assert.equal(saved.body.version, 2, 'a document steps were inserted into is saved as version 2');
  const insertedSystem = saved.body.clients.find(item => item.name === 'Gemini CLI').systems.find(item => item.name === 'macOS / Linux');
  assert.deepEqual(insertedSystem.blocks.map(item => item.kind === 'step' ? `step:${item.title}` : item.title), ['step:安装与打开', 'step:填写配置', 'Terminal', 'step:验证接入成功', 'step:常见错误'], 'the saved system interleaves steps and code');
  assert.equal(insertedSystem.blocks.find(item => item.title === '填写配置').image, 'builtin:gemini', 'the configuration step references the bundled illustration, no bytes');
  assert.equal(insertedSystem.blocks.find(item => item.title === 'Terminal').content, replaced.clients[1].systems[0].blocks[0].content, 'the code that was there is kept exactly');
  // Steps can be reordered, and a bad one is caught before any request.
  await openEditor(5);
  card = clientCard(0);
  const firstStep = card.locator('[data-helper-guide-step]').first();
  assert.equal((await firstStep.locator('input').first().inputValue()), '安装与打开');
  await firstStep.getByRole('button', { name: '下移', exact: true }).click();
  await frames();
  assert.equal((await card.locator('[data-helper-guide-step]').first().locator('input').first().inputValue()), '填写配置', 'the move button swaps the two steps');
  await card.locator('[data-helper-guide-add-step]').click();
  await frames();
  const custom = card.locator('[data-helper-guide-step]').last();
  await custom.getByLabel('说明', { exact: true }).fill('缺少标题');
  before = calls.length;
  await admin.getByRole('button', { name: '保存', exact: true }).click();
  await admin.getByRole('alert').filter({ hasText: '步骤标题' }).waitFor();
  assert.equal(calls.slice(before).some(call => call.method === 'PUT'), false, 'an invalid step is caught in the editor, before any request');
  await custom.getByLabel('步骤标题', { exact: true }).fill('自定义核验');
  await custom.getByLabel('说明', { exact: true }).fill('用一张小图说明核验方式。');
  // A pasted or picked picture uploads as itself; the step then references the opaque id.
  const uploadResponse = page.waitForResponse(response => /\/_helper\/api\/native\/groups\/5\/key-guide\/images$/.test(new URL(response.url()).pathname) && response.request().method() === 'POST');
  await custom.locator('input[type="file"]').setInputFiles({ name: 'check.png', mimeType: 'image/png', buffer: Buffer.from('89504e470d0a1a0a0000000d4948445200000001000000010806000000' + '1f15c4890000000d49444154789c626001000000ffff03000006000557bfabd40000000049454e44ae426082', 'hex') });
  const uploaded = JSON.parse(await (await uploadResponse).body().then(body => body.toString())).id;
  assert.match(uploaded, /^[0-9a-f]{32}$/, 'the upload answers an opaque id');
  await page.waitForFunction(() => !document.querySelector('dialog .gh-step-note-loading'), undefined, { timeout: 5000 }).catch(() => {});
  saved = await save();
  await admin.waitFor({ state: 'detached' });
  const macBlocks = saved.body.clients[0].systems[0].blocks;
  assert.deepEqual(macBlocks.filter(item => item.kind === 'step').map(item => item.title).slice(0, 2), ['填写配置', '安装与打开'], 'the swapped order is saved');
  const customSaved = macBlocks.find(item => item.title === '自定义核验');
  assert.equal(customSaved.kind, 'step'); assert.equal(customSaved.image, uploaded); assert.equal(customSaved.text, '用一张小图说明核验方式。');
  // Saving while an upload is still in flight is refused in the editor, before the request.
  await openEditor(5);
  card = clientCard(0);
  await card.locator('[data-helper-guide-add-step]').click();
  await frames();
  const busyStep = card.locator('[data-helper-guide-step]').last();
  await busyStep.getByLabel('步骤标题', { exact: true }).fill('上传中的步骤');
  await busyStep.getByLabel('说明', { exact: true }).fill('这张图片还在上传。');
  const pendingUploads = [];
  await page.route('**/_helper/api/native/groups/5/key-guide/images', route => pendingUploads.push(() => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ id: '0'.repeat(32) }) })));
  await busyStep.locator('input[type="file"]').setInputFiles({ name: 'slow.png', mimeType: 'image/png', buffer: Buffer.from('89504e470d0a1a0a0000000d4948445200000001000000010806000000' + '1f15c4890000000d49444154789c626001000000ffff03000006000557bfabd40000000049454e44ae426082', 'hex') });
  await busyStep.getByText('正在上传…', { exact: true }).waitFor();
  before = calls.length;
  await admin.getByRole('button', { name: '保存', exact: true }).click();
  await admin.getByRole('alert').filter({ hasText: '图片还在上传' }).waitFor();
  assert.equal(calls.slice(before).some(call => call.method === 'PUT'), false, 'a save never outruns its pictures');
  for (const resume of pendingUploads.splice(0)) resume();
  await page.unroute('**/_helper/api/native/groups/5/key-guide/images');
  await admin.getByRole('button', { name: '取消', exact: true }).click();
  await admin.waitFor({ state: 'detached' });

  /* ---- The member reads the steps: the uploaded picture and the bundled one -------------------- */
  await as('user', 'keys');
  await page.evaluate(() => { fixture.bind(7, 5); fixture.rows([7]); });
  const imagesBefore = calls.filter(call => call.path.includes('/images/')).length;
  await open(7);
  assert.equal(await overlay.getAttribute('data-helper-guide'), 'replace');
  await keySettled();
  await host.locator('img.gh-step-image').first().waitFor();
  const pictures = await host.evaluate(region => [...region.querySelectorAll('img')].map(img => img.currentSrc || img.src));
  assert.equal(pictures.some(src => src.startsWith('data:image/png;base64,')), true, 'the uploaded picture is read back as a data URL inside the guide');
  assert.equal(pictures.some(src => src.endsWith('/_helper/static/guides/claude.webp')), true, 'the bundled illustration is a static same-origin file');
  const memberImages = calls.filter(call => /^\/_helper\/api\/native\/keys\/7\/key-guide\/images\/[0-9a-f]{32}$/.test(call.path));
  assert.equal(memberImages.length, 1, 'the member reads the one uploaded picture through her own key');
  assert.equal(memberImages[0].authorization, 'Bearer fixture-user-jwt');
  assert.equal(calls.filter(call => call.path.includes('/images/')).length - imagesBefore >= 1, true);
  await page.screenshot({ path: path.join(directory, 'key-guide-steps.png'), fullPage: true });
  await closeNative();

  /* ---- The key is filled in exactly once, exactly where the placeholders are ------------------- */
  const tokenDoc = {
    text: '', mode: 'append', base_url: SITE, model: 'glm-4.7',
    clients: [{ name: 'Forms', systems: [{ name: 'macOS / Linux', blocks: [
      { title: 'forms', content: 'bare YOUR_API_KEY\nbracket [[API_KEY]]\nword [[YOUR_API_KEY]]\nlong MY_YOUR_API_KEY2 and XYOUR_API_KEY\nmatrix [[MY_YOUR_API_KEY]]\nbang NOT_YOUR_API_KEY!\ntoml [[servers]]\nbase [[BASE_URL]]/v1' },
    ] }] }],
  };
  api.guides.set(4, tokenDoc);
  await page.evaluate(() => { fixture.bind(7, 4); fixture.rows([7, 2]); });
  api.keyGroups.set(7, 4);
  const readsBefore = keys.reads.length;
  await open(7);
  await tab.click(); await host.waitFor();
  await keySettled();
  const expected = [
    `bare ${keys.keyOf(7)}`, `bracket ${keys.keyOf(7)}`, `word ${keys.keyOf(7)}`,
    'long MY_YOUR_API_KEY2 and XYOUR_API_KEY', 'matrix [[MY_YOUR_API_KEY]]', 'bang NOT_YOUR_API_KEY!',
    'toml [[servers]]', `base ${SITE}/v1`,
  ].join('\n');
  assert.deepEqual(expand(tokenDoc.clients[0].systems[0].blocks[0].content, 'glm-4.7', keys.keyOf(7)), expected, 'the test mirror agrees on every token form');
  shown = await shownGuide();
  assert.equal(shown.blocks[0].content, expected, 'every token form is filled or kept exactly as written');
  await copy(0, expected);
  assert.equal((await host.innerText()).includes(`。这份配置连接到其他站点：${new URL(SITE).host}`), true, 'a guide pointing at another site names that host out loud');
  await closeNative();
  await open(2);
  await tab.click(); await host.waitFor(); await keySettled();
  shown = await shownGuide();
  assert.equal(shown.blocks[0].content.includes(keys.keyOf(2)), true, 'another key in the same group fills in its own value, not its neighbour’s');
  assert.equal(shown.blocks[0].content.includes(keys.keyOf(7)), false);
  await closeNative();
  // Neither the hidden appended tab nor a visible system without placeholders needs a detail.
  const mixed = structuredClone(tokenDoc);
  mixed.clients[0].systems.unshift({ name: 'Help', blocks: [{ title: 'Example', content: '[[servers]]' }] });
  api.guides.set(4, mixed);
  const beforeSystem = keys.reads.length;
  await open(2);
  await tab.click(); await host.waitFor(); await frames();
  assert.equal(keys.reads.length, beforeSystem);
  assert.equal(await host.locator('code').innerText(), '[[servers]]');
  await host.getByRole('tab', { name: 'macOS / Linux', exact: true }).click();
  await keySettled();
  assert.equal(keys.reads.length, beforeSystem + 1);
  assert((await host.locator('code').innerText()).includes(keys.keyOf(2)));
  await closeNative();
  // A document without a key placeholder never asks for the key at all.
  api.guides.set(4, added);
  const idleReads = keys.reads.length;
  await open(2);
  await tab.click(); await host.waitFor(); await frames();
  assert.equal(keys.reads.length, idleReads, 'no placeholder, no read of the key detail');
  await closeNative();
  assert.equal(keys.reads.length - readsBefore >= 2, true, 'the filled reads happened');

  /* ---- A key the site cannot hand over degrades; a changed situation withdraws the guide ------- */
  api.guides.set(4, tokenDoc);
  const degraded = async (label, prepare) => {
    const read = keyReadFor(7);
    await prepare();
    await open(7);
    await tab.click(); await host.waitFor();
    await settledKey(read);
    shown = await shownGuide();
    assert.equal(shown.blocks[0].content.includes('YOUR_API_KEY'), true, `${label}: the written placeholders stay`);
    assert.equal(shown.blocks[0].content.includes(KEY_MARK), false, `${label}: nothing is half-filled`);
    assert.equal((await host.innerText()).includes('手动替换'), true, `${label}: the manual hint is back`);
    assert.equal(await overlay.getAttribute('data-helper-guide'), 'tab', `${label}: the guide itself stays`);
    await closeNative();
  };
  await degraded('a server error', async () => { keys.fail = 500; });
  await degraded('a masked key', async () => { keys.mutate = data => ({ ...data, key: 'sk-fix****0000' }); });
  await degraded('an empty key', async () => { keys.mutate = data => ({ ...data, key: '' }); });
  await degraded('unsafe shell syntax', async () => { keys.mutate = data => ({ ...data, key: 'unsafe-$USER-shell-value' }); });
  // A custom key has no mandatory sk- prefix; its words are inserted verbatim.
  keys.mutate = data => ({ ...data, key: 'custom_KEY_YOUR_API_KEY_4' });
  {
    const read = keyReadFor(7);
    await open(7);
    await tab.click(); await host.waitFor();
    await settledKey(read);
    shown = await shownGuide();
    assert.equal(shown.blocks[0].content.includes('custom_KEY_YOUR_API_KEY_4'), true, 'the key is inserted verbatim');
    assert.equal(shown.blocks[0].content.includes('glm-4.7'), false, 'nothing inside the key is expanded again');
    assert.equal(shown.blocks[0].content.split('custom_KEY_YOUR_API_KEY_4').length - 1, 3, 'the one read fills every placeholder of the block');
    await closeNative();
  }
  const withdrawn = async (label, prepare) => {
    const read = keyReadFor(7);
    await prepare();
    await open(7);
    await tab.click().catch(() => {}); // the guide may already be gone by the time the click lands
    await settledKey(read);
    await frames();
    await intact(label);
    await closeNative();
  };
  await withdrawn('the key is no longer hers (403)', async () => { keys.fail = 403; });
  await withdrawn('the key now belongs to someone else', async () => { keys.mutate = data => ({ ...data, user_id: MEMBER + 1 }); });
  await withdrawn('the key moved to another group', async () => { keys.mutate = data => ({ ...data, group_id: 999 }); });
  await withdrawn('the answer is not the site’s shape', async () => { keys.shape = { code: 7, message: 'no', data: null }; });
  keys.shape = undefined;

  /* ---- Late key answers never reach another dialog --------------------------------------------- */
  const parkedKey = async id => {
    for (let n = 0; n < 400 && !keys.parkedCount(id); n++) await new Promise(done => setTimeout(done, 5));
    assert.ok(keys.parkedCount(id), `the key detail read for key ${id} reached the server`);
  };
  await page.evaluate(() => { fixture.bind(8, 4); fixture.rows([7, 8]); });
  api.keyGroups.set(8, 4);
  keys.hold.add('7'); keys.hold.add('8');
  api.guides.set(4, { ...tokenDoc, mode: 'replace' });
  const eight = keyReadFor(8);
  await clickKey(7); await parkedKey('7');
  await closeNative(); // A's dialog closes while its key read is still parked
  await clickKey(8); await parkedKey('8');
  keys.release('8'); await settledKey(eight);
  await keySettled();
  shown = await shownGuide();
  assert.equal(shown.blocks[0].content.includes(keys.keyOf(8)), true, "B's dialog fills B's key");
  keys.release('7'); // A's answer arrives last
  await frames();
  shown = await shownGuide();
  assert.equal(shown.blocks[0].content.includes(keys.keyOf(7)), false, "A's late key never reaches B's dialog");
  assert.equal(shown.blocks[0].content.includes(keys.keyOf(8)), true);
  await closeNative();
  // A dialog closed before the answer forgets everything about it.
  await clickKey(7); await parkedKey('7');
  await closeNative();
  keys.release('7');
  await frames();
  assert.equal(await page.locator('[data-helper-guide-content], [data-helper-guide-tab]').count(), 0, 'a closed dialog drops the key answer with it');
  // A session that changed under the dialog gets nothing either.
  await clickKey(7); await parkedKey('7');
  await page.evaluate(() => fixture.identity('fixture-admin-jwt'));
  keys.release('7');
  await frames();
  assert.equal((await overlay.textContent()).includes(keys.keyOf(7)), false, 'the prior session’s key detail never reaches the dialog');
  assert.equal(await host.count(), 0, 'changing sessions removes the entire private reader');
  assert.equal(await overlay.getAttribute('data-helper-guide'), null);
  await closeNative();
  // Leave the administrator identity in place for the subsequent account-list suite.
  keys.hold.clear();
  api.guides.set(4, added);
  await page.evaluate(() => { fixture.bind(7, null); fixture.bind(8, null); fixture.rows([1, 2]); });

  /* ---- What stayed private ------------------------------------------------------------------ */
  const elsewhere = new Set(calls.slice(away, back)), own = call => !elsewhere.has(call) && !call.path.endsWith('/session/revoke');
  const opaque = text => text.replace(/[0-9a-f]{32}/g, 'H').replace(/\d+/g, 'N');
  const everything = calls.slice(firstCall), members = everything.filter(call => call.authorization === 'Bearer fixture-user-jwt' && own(call));
  assert.deepEqual([...new Set(members.map(call => `${call.method} ${opaque(call.path)}`))].sort(), ['GET /_helper/api/native/keys/N/key-guide', 'GET /_helper/api/native/keys/N/key-guide/images/H'], 'on the key list a member only ever asks for the guide of a key and its pictures');
  assert.deepEqual([...new Set(everything.filter(call => call.authorization !== 'Bearer fixture-user-jwt' && own(call)).map(call => `${call.method} ${opaque(call.path)}`))].sort(), ['GET /_helper/api/native/groups/N/key-guide', 'GET /_helper/api/native/groups/N/key-guide/images/H', 'POST /_helper/api/native/groups/N/key-guide/images', 'PUT /_helper/api/native/groups/N/key-guide'], 'the editor only reads and saves the guide of a group and its pictures');
  assert.equal(everything.some(call => call.path.endsWith('/status') && !elsewhere.has(call)), false, 'neither the key list nor the group list asks for the administrator status');
  for (const read of keys.reads) assert.equal(read.authorization, 'Bearer fixture-user-jwt', 'the key detail is read with the member’s own session only');
  for (const call of everything) {
    assert.equal(JSON.stringify(call).includes(KEY_MARK), false, `the key is in no Helper request: ${call.path}`);
    assert.equal(call.method === 'PUT' || !JSON.stringify(call.body ?? '').includes('GUIDE-'), true, `a guide leaves the browser only when it is saved: ${call.path}`);
  }
  for (const item of sent) {
    assert.equal(item.split(' ')[1].startsWith(origin + '/'), true, `the page talks only to its own origin: ${item.slice(0, 120)}`);
    assert.equal(item.includes(KEY_MARK), false, 'the key is sent nowhere');
  }
  assert.deepEqual(await page.evaluate(() => fixture.keyReads()), [], 'the Helper never reads the key or the code the official dialog shows');
  page.off('request', onRequest);
  return [
    'no guide: official Use Key dialog untouched',
    'guide built from a template, previewed and saved',
    'guide joins the client tabs of the official dialog',
    'guide tabs, systems, files and copy',
    'guide hands back to official tabs',
    'editing a saved guide: checks, failed save, retry',
    'replace hides the official tutorial, official close works',
    'late replies never reach another dialog',
    'no guide, failed read or broken document keeps the official tutorial',
    'guide only for a clicked key row',
    'every template',
    'guide switched from added to replacing in the editor',
    'withdrawn guide brings the official tutorial back',
    'preview follows the client being edited',
    'narrow screens and cards',
    'picture steps: template walk, insert into an old client, reorder, validation, upload, no save while uploading',
    'member reads uploaded and bundled pictures without external requests',
    'own key filled in by every token form, whole words only, no recursion, verbatim copy',
    'unreadable key degrades to placeholders; foreign or changed key withdraws the guide',
    'late key answers never reach another dialog, session or closed dialog',
    'key detail read only from the member endpoint; no key sent to Helper',
  ];
};
