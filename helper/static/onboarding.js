/* 「使用前必读」 reader and administrator editor. The reader is mounted by the portal
 * feature page with the payload of GET /_helper/api/portal/guide already fetched; the editor
 * opens its own dialog from the console's modules page and talks to /_helper/api/admin/guide
 * through the console's api(). Step markup comes from window.helperGuideSteps; this file owns
 * chapter navigation, the links the server offers and the document shape.
 * Text always goes in through textContent, and no key, token or request header is read here.
 */
'use strict';
(() => {
  if (window.helperOnboarding) return;
  const CHAPTERS = ['keys', 'topup', 'status', 'models', 'errors'];
  const CUSTOM_ID = /^c[0-9a-f]{8}$/;
  const CHAPTER_MAX = 12;
  function newChapterId(taken) {
    for (;;) {
      const bytes = new Uint8Array(4); crypto.getRandomValues(bytes);
      const id = 'c' + [...bytes].map(byte => byte.toString(16).padStart(2, '0')).join('');
      if (!taken.includes(id)) return id;
    }
  }
  const STEP_MIN = 1, STEP_MAX = 12, CHAPTER_TITLE_MAX = 60, DOCUMENT_MAX = 60 * 1024;
  const LINK_LABELS = { keys: 'API 密钥', topup: '充值', redeem: '兑换', status: '渠道状态', models: '可用模型', errors: '使用记录' };
  const CHAPTER_LINKS = { keys: ['keys'], topup: ['topup', 'redeem'], status: ['status'], models: ['models'], errors: ['errors'] };
  // The shared component resolves built-ins. Only opaque upload IDs go to the image API.
  const UPLOADED = /^[0-9a-f]{32}$/;
  const CONTROL = /[\p{Cc}\p{Cf}\p{Cs}]/u;
  const PATHS = {
    left: 'M15.75 19.5L8.25 12l7.5-7.5',
    right: 'M8.25 4.5l7.5 7.5-7.5 7.5',
    up: 'M4.5 15.75l7.5-7.5 7.5 7.5',
    down: 'M19.5 8.25l-7.5 7.5-7.5-7.5',
    x: 'M6 18L18 6M6 6l12 12',
    plus: 'M12 4.5v15m7.5-7.5h-15',
    external: 'M13.5 6H5.25A2.25 2.25 0 003 8.25v10.5A2.25 2.25 0 005.25 21h10.5A2.25 2.25 0 0018 18.75V10.5m-4.5-7.5H21m0 0v7.5m0-7.5L10.5 13.5',
  };
  function h(tag, properties, ...children) {
    const node = document.createElement(tag);
    for (const [name, value] of Object.entries(properties || {})) {
      if (value === undefined || value === null || value === false) continue;
      if (name === 'class') node.className = value;
      else if (name === 'text') node.textContent = value;
      else if (name.startsWith('on')) node.addEventListener(name.slice(2), value);
      else if (['value', 'checked', 'disabled', 'hidden', 'readOnly', 'tabIndex'].includes(name)) node[name] = value;
      else node.setAttribute(name, String(value));
    }
    for (const child of children.flat(Infinity)) if (child !== null && child !== undefined && child !== false) node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    return node;
  }
  function icon(name, className = 'onb-icon') {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    for (const [key, value] of Object.entries({ viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', 'stroke-width': '1.5', 'stroke-linecap': 'round', 'stroke-linejoin': 'round', class: className, 'aria-hidden': 'true' })) svg.setAttribute(key, value);
    const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    path.setAttribute('d', PATHS[name]); svg.append(path); return svg;
  }
  const str = value => typeof value === 'string' ? value : '';
  const stepsOf = chapter => Array.isArray(chapter?.steps) ? chapter.steps.filter(step => step && typeof step === 'object') : [];
  const chaptersOf = doc => Array.isArray(doc?.chapters) ? doc.chapters.filter(chapter => chapter && typeof chapter === 'object') : [];
  const copy = value => JSON.parse(JSON.stringify(value));

  // ---- Images -------------------------------------------------------------------------------------
  // io.load answers a stored reference: uploads go through the route of the current surface
  // (portal or admin, whichever request function the caller passes), built-ins are static files.
  function makeLoad(request) {
    return async id => {
      const reference = str(id);
      if (!UPLOADED.test(reference)) throw new Error('图片引用无效');
      const body = await request(`/guide/images/${reference}`);
      if (!body || typeof body.src !== 'string') throw new Error('图片数据不完整');
      return { src: body.src };
    };
  }
  // ---- Links --------------------------------------------------------------------------------------
  // Only the URLs the server sends are rendered; anything that fails to parse as a plain
  // fully-qualified http(s) address is dropped rather than fixed up. They open in a new tab,
  // never inside this iframe, and never carry referrer or opener back.
  function safeLink(href) {
    if (typeof href !== 'string' || !href.trim()) return null;
    let url; try { url = new URL(href.trim()); } catch (_) { return null; }
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || !url.hostname) return null;
    if (url.search || url.hash) return null;
    return url.href;
  }
  function linkAnchor(href, label) {
    return h('a', { class: 'onb-link', href, target: '_blank', rel: 'noopener noreferrer' }, label, icon('external', 'onb-icon onb-icon-small'));
  }
  function chapterLinks(id, links, statusUrl) {
    const anchors = [];
    for (const key of CHAPTER_LINKS[id] || []) {
      const href = safeLink(links?.[key]);
      if (href) anchors.push(linkAnchor(href, LINK_LABELS[key]));
    }
    if (id === 'status') {
      const external = safeLink(statusUrl);
      if (external && external.startsWith('https:')) {
        let host = ''; try { host = new URL(external).host; } catch (_) { host = ''; }
        anchors.push(linkAnchor(external, `站点状态页（${host}）`));
      }
    }
    return anchors;
  }

  // ---- The handbook's safe Markdown subset ----------------------------------------------------------
  // Only the step 说明 is ever parsed here: **bold**, *italic*, `inline code` and lines that start
  // with - or 1. as a list. Everything is built as whitelist DOM nodes — a raw HTML tag, a URL, an
  // image reference, an unmatched or empty marker and anything unsupported stays verbatim text.
  // Title, caption and the per-group key guides never go through this.

  // Emphasis inside one line: a run of exactly two stars opens bold, exactly one opens italic,
  // and the closing marker is the next occurrence with non-empty, non-blank-edged content.
  // A run of three or more stars is unsupported syntax and stays verbatim, as does any run whose
  // span never closes. No recursion: markers inside a span stay literal, keeping input deterministic.
  function emphasis(part, h) {
    const out = [];
    let buffer = '', i = 0;
    const flush = () => { if (buffer) { out.push(buffer); buffer = ''; } };
    while (i < part.length) {
      if (part[i] !== '*') { buffer += part[i]; i += 1; continue; }
      let run = 0;
      while (part[i + run] === '*') run += 1;
      const marker = '*'.repeat(run);
      if (run > 2) { buffer += marker; i += run; continue; }
      // Do not close a stray single star on the first half of a later **bold** pair.
      const close = part.indexOf('*', i + run);
      const exact = close >= 0 && part.startsWith(marker, close) && part[close + run] !== '*';
      const body = exact && close > i + run ? part.slice(i + run, close) : '';
      if (!body || /^\s|\s$/.test(body)) { buffer += marker; i += run; continue; }
      flush();
      out.push(h(run === 2 ? 'strong' : 'em', { class: run === 2 ? 'onb-md-strong' : 'onb-md-em', text: body }));
      i = close + run;
    }
    flush();
    return out;
  }
  // Code spans bind first and never nest: the first valid pair of backticks wins, its content is
  // verbatim (asterisks included), and an unclosed, empty or blank-edged span is literal text whose
  // backtick rejoins the plain stream — so a stray ` never swallows the rest of the paragraph.
  function inlineMarkdown(line, h) {
    const out = [];
    let rest = line, plain = '';
    const flush = () => { if (plain) { out.push(...emphasis(plain, h)); plain = ''; } };
    while (rest.length) {
      const tick = rest.indexOf('`');
      if (tick < 0) { plain += rest; break; }
      plain += rest.slice(0, tick);
      rest = rest.slice(tick + 1);
      const close = rest.indexOf('`');
      const body = close > 0 ? rest.slice(0, close) : '';
      if (close > 0 && body && !/^\s|\s$/.test(body)) {
        flush();
        out.push(h('code', { class: 'onb-md-code', text: body }));
        rest = rest.slice(close + 1);
      } else {
        plain += '`';
      }
    }
    flush();
    return out;
  }
  // Inline markup is line-scoped: a marker that opens on one line never pairs on the next, so a
  // forgotten closer degrades exactly one line instead of swallowing the paragraph. Newlines
  // between the lines stay verbatim text nodes (pre-wrap renders them as before).
  function inlineBlock(body, h) {
    const out = [];
    body.split('\n').forEach((line, n) => {
      if (n) out.push('\n');
      out.push(...inlineMarkdown(line, h));
    });
    return out;
  }
  // The one public entry: the exact source text in, one whitelist node out. No markup at all yields
  // the same single <p class="gh-step-text"> the component always rendered, so plain handbooks keep
  // their exact shape. Anything richer becomes blocks inside one .onb-md container: paragraphs keep
  // newlines verbatim (blank lines included), consecutive - or N. lines become one list each.
  function markdownText(source, h) {
    const text = str(source);
    const plain = () => h('p', { class: 'gh-step-text', text });
    if (!/[*`]/.test(text) && !/^(?:[-*] |\d+\. )/m.test(text)) return plain();
    const blocks = [];
    let textLines = [], list = null;
    const flushText = () => {
      if (!textLines.length) return;
      const body = textLines.join('\n');
      textLines = [];
      if (!body.trim()) return;
      blocks.push({ kind: 'text', body });
    };
    const flushList = () => { if (list && list.items.length) blocks.push(list); list = null; };
    for (const line of text.split('\n')) {
      const item = line.match(/^(?:([-*])|(\d+)\.) (.*)$/);
      if (item && item[3].trim()) {
        const ordered = item[2] !== undefined;
        if (!list || list.ordered !== ordered) { flushText(); flushList(); list = { kind: 'list', ordered, start: ordered ? parseInt(item[2], 10) : 0, items: [] }; }
        list.items.push(item[3]);
        continue;
      }
      flushList();
      textLines.push(line);
    }
    flushText(); flushList();
    if (!blocks.length) return plain();
    if (blocks.length === 1 && blocks[0].kind === 'text') {
      return h('p', { class: 'gh-step-text' }, inlineBlock(blocks[0].body, h));
    }
    return h('div', { class: 'onb-md' }, blocks.map(block => block.kind === 'text'
      ? h('p', { class: 'onb-md-text' }, inlineBlock(block.body, h))
      : h(block.ordered ? 'ol' : 'ul', { class: 'onb-md-list', ...(block.ordered && block.start > 1 ? { start: String(block.start) } : {}) },
          block.items.map(item => h('li', { class: 'onb-md-item' }, inlineMarkdown(item, h))))));
  }

  // The editor's one formatting control lives here with the parser it serves: wrap the textarea's
  // selection in ** markers (or unwrap an already-wrapped selection), insert a placeholder pair at
  // the caret, and re-select the affected range so a second press toggles back. The 2000-character
  // step limit is enforced before the change so a wrap never strands an unsaveable draft.
  function markdownTools(textarea, sync, io, h) {
    return h('button', { type: 'button', class: 'onb-md-bold', 'aria-label': '加粗选中文字', title: '加粗选中文字（再次点击取消）', onclick: () => {
      const value = textarea.value;
      const start = Math.min(textarea.selectionStart ?? 0, textarea.selectionEnd ?? 0);
      const end = Math.max(textarea.selectionStart ?? 0, textarea.selectionEnd ?? 0);
      const before = value.slice(0, start), picked = value.slice(start, end), after = value.slice(end);
      let next, selStart, selEnd;
      if (picked.includes('\n')) {
        // Emphasis never spans a newline. Preserve the list prefix and surrounding
        // spaces on each line, and reselect whole lines for the inverse operation.
        const lines = picked.split('\n').map(line => line.match(/^(\s*(?:(?:[-*]|\d+\.)\s+)?)(.*?)(\s*)$/));
        const unwrap = lines.every(([, , body]) => !body || /^\*\*.+\*\*$/.test(body));
        const formatted = lines.map(([, prefix, body, suffix]) => {
          if (body) body = unwrap ? body.slice(2, -2) : `**${body}**`;
          return prefix + body + suffix;
        }).join('\n');
        next = before + formatted + after;
        selStart = start; selEnd = start + formatted.length;
      } else if (picked && before.endsWith('**') && after.startsWith('**')) {
        next = before.slice(0, -2) + picked + after.slice(2);
        selStart = start - 2; selEnd = selStart + picked.length;
      } else {
        const insert = picked || '加粗文字';
        next = `${before}**${insert}**${after}`;
        selStart = start + 2; selEnd = selStart + insert.length;
      }
      if ([...next].length > 2000) { io.error?.('步骤说明不能超过 2000 个字符，无法再加粗'); return; }
      textarea.value = next;
      textarea.focus({ preventScroll: true });
      textarea.setSelectionRange(selStart, selEnd);
      sync();
    } }, h('span', { class: 'onb-md-bold-glyph', text: 'B', 'aria-hidden': 'true' }));
  }
  const markdownHint = '支持 **加粗**、*斜体*、`代码`，以及单独一行以 - 或 1. 开头的列表；其余符号与未闭合的标记按原文显示。';
  const markdownPlaceholder = '要做什么、怎么做；保留换行，支持加粗、斜体、行内代码和列表。';

  // ---- Reader -------------------------------------------------------------------------------------
  function render(payload, request) {
    const doc = payload?.document && typeof payload.document === 'object' ? payload.document : {};
    const links = payload?.links && typeof payload.links === 'object' ? payload.links : {};
    const load = makeLoad(request);
    const io = { load, renderText: markdownText };
    const chapters = chaptersOf(doc).map((chapter, n) => ({ id: str(chapter.id), title: str(chapter.title).trim() || `章节 ${n + 1}`, steps: stepsOf(chapter) }));
    const shell = h('section', { class: 'onb', 'data-onb': 'reader' });
    if (!chapters.length || !chapters.some(chapter => chapter.steps.length)) {
      shell.append(h('p', { class: 'onb-empty', role: 'note' }, '本站暂未提供必读内容，请直接向管理员咨询使用方法。'));
      return shell;
    }
    const mobile = h('select', { class: 'input onb-select', 'aria-label': '选择章节', onchange: event => activate(Number(event.target.value)) });
    const railList = h('div', { class: 'onb-rail-list', role: 'tablist', 'aria-label': '必读章节' });
    const rail = h('nav', { class: 'onb-rail', 'aria-label': '章节' }, railList);
    const panels = h('div', { class: 'onb-panels' });
    const live = h('p', { class: 'onb-sr-only', role: 'status', 'aria-live': 'polite' });
    const stepNode = step => window.helperGuideSteps?.render ? window.helperGuideSteps.render(step, io) : h('div', { class: 'onb-step-missing' }, '教程组件未加载');
    const uid = `onb-${Math.random().toString(36).slice(2, 8)}`;
    const views = chapters.map((chapter, n) => {
      const anchors = chapterLinks(chapter.id, links, str(doc.status_url));
      const list = h('ol', { class: 'onb-steps' });
      const panel = h('section', { class: 'onb-panel', 'data-onb-chapter': chapter.id, role: 'tabpanel', id: `${uid}-panel-${n}`, 'aria-label': chapter.title, hidden: n !== 0 },
        h('h2', { class: 'onb-panel-title', text: chapter.title }), list,
        anchors.length ? h('p', { class: 'onb-actions' }, anchors) : null,
        h('div', { class: 'onb-turn' },
          h('button', { type: 'button', class: 'btn btn-secondary btn-sm onb-prev', onclick: () => activate(n - 1) }, icon('left', 'onb-icon onb-icon-small'), '上一章'),
          h('button', { type: 'button', class: 'btn btn-secondary btn-sm onb-next', onclick: () => activate(n + 1) }, '下一章', icon('right', 'onb-icon onb-icon-small'))));
      return { chapter, panel, list };
    });
    const tabs = chapters.map((chapter, n) => h('button', {
      type: 'button', class: 'onb-rail-item', role: 'tab', 'aria-selected': String(n === 0), 'aria-controls': `${uid}-panel-${n}`, id: `${uid}-tab-${n}`, tabIndex: n === 0 ? 0 : -1,
      onclick: () => activate(n),
    }, h('span', { class: 'onb-rail-name', text: chapter.title }), h('span', { class: 'onb-rail-count', text: `${chapter.steps.length} 步` })));
    railList.append(...tabs);
    railList.addEventListener('keydown', event => {
      const current = tabs.indexOf(document.activeElement);
      if (current < 0) return;
      const next = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1 : event.key === 'ArrowDown' || event.key === 'ArrowRight' ? (current + 1) % tabs.length : event.key === 'ArrowUp' || event.key === 'ArrowLeft' ? (current - 1 + tabs.length) % tabs.length : -1;
      if (next < 0) return;
      event.preventDefault(); activate(next); tabs[next].focus();
    });
    mobile.replaceChildren(...chapters.map((chapter, n) => h('option', { value: String(n) }, `${n + 1}. ${chapter.title}`)));
    function activate(n) {
      const active = Math.max(0, Math.min(n, chapters.length - 1));
      views.forEach((view, index) => {
        const chosen = index === active;
        // Only request authenticated images once their chapter is actually opened.
        if (chosen && !view.list.childElementCount) {
          view.list.append(...view.chapter.steps.map(step => h('li', { class: 'onb-step' }, stepNode(step))));
        }
        view.panel.hidden = !chosen;
        tabs[index].setAttribute('aria-selected', String(chosen));
        tabs[index].tabIndex = chosen ? 0 : -1;
        const prev = view.panel.querySelector('.onb-prev'), forward = view.panel.querySelector('.onb-next');
        if (prev) prev.disabled = active === 0;
        if (forward) forward.disabled = active === views.length - 1;
      });
      mobile.value = String(active);
      live.textContent = `正在查看「${chapters[active].title}」`;
      if (shell.isConnected) window.scrollTo(0, 0);
    }
    views.forEach(view => panels.append(view.panel));
    shell.append(h('div', { class: 'onb-mobile' }, mobile), h('div', { class: 'onb-body' }, rail, panels), live);
    activate(0);
    return shell;
  }

  // ---- Administrator editor -----------------------------------------------------------------------
  function normalizeStep(step) {
    return { kind: 'step', title: str(step?.title), text: str(step?.text), image: str(step?.image), caption: str(step?.caption) };
  }
  function normalize(doc) {
    return {
      status_url: str(doc?.status_url).trim(),
      chapters: chaptersOf(doc).map(chapter => ({ id: str(chapter.id), title: str(chapter.title), steps: stepsOf(chapter).map(normalizeStep) })),
    };
  }
  function compact(doc) {
    return { status_url: doc.chapters.some(chapter => chapter.id === 'status') ? doc.status_url.trim() : '', chapters: doc.chapters.map(chapter => ({ id: chapter.id, title: chapter.title.trim(), steps: chapter.steps.map(step => ({ kind: 'step', title: step.title.trim(), text: step.text, image: step.image, caption: step.caption.trim() })) })) };
  }
  function validateDocument(doc) {
    const ids = doc.chapters.map(chapter => chapter.id);
    if (doc.chapters.length < 1) return '至少保留一章';
    if (doc.chapters.length > CHAPTER_MAX) return `最多 ${CHAPTER_MAX} 章`;
    if (new Set(ids).size !== ids.length) return '章节不能重复';
    if (ids.some(id => !CHAPTERS.includes(id) && !CUSTOM_ID.test(id))) return '章节编号无效，请删除后重新添加该章节';
    for (const chapter of doc.chapters) {
      const name = chapter.title.trim() || '未命名章节';
      if (!chapter.title.trim()) return '每章都需要标题';
      if ([...chapter.title].length > CHAPTER_TITLE_MAX || CONTROL.test(chapter.title)) return `章节标题须为 1 至 ${CHAPTER_TITLE_MAX} 个可见字符`;
      if (chapter.steps.length < STEP_MIN || chapter.steps.length > STEP_MAX) return `「${name}」的步骤须为 ${STEP_MIN} 至 ${STEP_MAX} 个`;
      for (const [index, step] of chapter.steps.entries()) {
        const where = `「${name}」第 ${index + 1} 步`;
        const shared = window.helperGuideSteps?.validate ? window.helperGuideSteps.validate(step) : '教程组件未加载';
        if (shared) return `${where}：${shared}`;
      }
    }
    if (doc.status_url && ids.includes('status')) {
      if (!doc.status_url.startsWith('https://') || !safeLink(doc.status_url) || /[?#]/.test(doc.status_url)) {
        return '独立状态页须为完整的 https 地址，不含账号、查询参数或片段';
      }
    }
    if (new TextEncoder().encode(JSON.stringify(compact(doc))).length > DOCUMENT_MAX) return '必读内容整体过大，最多 60 KiB';
    return '';
  }
  // A removal asks for a second click on the same control, like the key-guide editor.
  function armed(idle, prompt, label, action, classes = 'onb-mini-danger') {
    let timer = 0;
    const reset = button => { clearTimeout(timer); delete button.dataset.armed; button.textContent = idle; };
    return h('button', { type: 'button', class: classes, 'aria-label': label, title: label, onclick: event => {
      const button = event.currentTarget;
      if (button.dataset.armed) { reset(button); action(); return; }
      button.dataset.armed = 'true'; button.textContent = prompt;
      timer = setTimeout(() => { if (button.isConnected) reset(button); }, 4000);
    } }, idle);
  }

  function edit(api) {
    // One editor at a time: two dialogs editing the same document would race each other's versions.
    for (const stale of document.querySelectorAll('dialog.onb-editor-dialog')) stale.remove();
    const dialog = h('dialog', { class: 'modal-content helper-native-dialog onb-editor-dialog', 'aria-label': '编辑必读图文' });
    const body = h('div', { class: 'modal-body helper-native-body' }, h('p', { class: 'helper-native-message', role: 'status' }, '正在读取已保存的必读内容…'));
    const footer = h('div', { class: 'modal-footer helper-native-footer' });
    const heading = h('h3', { class: 'modal-title' }, '编辑必读图文');
    let open = true;
    const close = () => {
      if (!open) return;
      open = false;
      if (dialog.open) dialog.close();
      dialog.remove();
    };
    const closeButton = h('button', { type: 'button', class: 'btn btn-ghost btn-icon', 'aria-label': '关闭', onclick: close }, icon('x'));
    dialog.append(h('div', { class: 'modal-header' }, heading, closeButton), body, footer);
    dialog.addEventListener('cancel', () => close());
    document.body.append(dialog);
    dialog.showModal();
    const current = () => open && dialog.isConnected;
    const done = (async () => {
      try {
        const { data, etag } = await api('/guide', 'GET', undefined, { etag: true });
        if (!current()) return;
        buildEditor(data && typeof data === 'object' ? data : {}, typeof etag === 'string' ? etag : '');
      } catch (error) {
        if (!current()) return;
        body.replaceChildren(h('p', { class: 'helper-native-message error', role: 'alert' }, `必读内容读取失败：${error?.message || '请稍后重试'}`));
      }
    })();

    function buildEditor(payload, etag) {
      const defaults = normalize(payload.defaults || {});
      const doc = normalize(payload.document || payload.defaults || {});
      const state = { chapter: 0, busy: 0, saving: false, saved: etag };
      const feedback = h('p', { class: 'helper-native-message error', role: 'alert', hidden: true });
      const status = h('p', { class: 'helper-native-message success', role: 'status', hidden: true });
      const dirty = h('span', { class: 'onb-dirty', hidden: true, text: '有未保存的修改' });
      heading.append(dirty);
      const warn = message => { feedback.textContent = message; feedback.hidden = false; status.hidden = true; };
      const note = message => { status.textContent = message; status.hidden = false; feedback.hidden = true; };
      const io = {
        renderText: markdownText,
        markdownTools,
        markdownHint,
        markdownPlaceholder,
        upload: async file => {
          if (!(file instanceof Blob)) throw new Error('请选择图片文件');
          if (!['image/png', 'image/jpeg', 'image/webp'].includes(file.type)) throw new Error('仅支持 PNG、JPEG 或 WebP 图片');
          if (file.size > 2 * 1024 * 1024) throw new Error('图片不能超过 2 MiB');
          state.busy++; paintBusy();
          try {
            const body = await api('/guide/images', 'POST', file);
            if (!body || typeof body.id !== 'string' || !UPLOADED.test(body.id)) throw new Error('上传响应不完整');
            return { id: body.id };
          } finally { state.busy = Math.max(0, state.busy - 1); paintBusy(); }
        },
        error: message => warn(str(message) || '图片操作失败'),
        current,
      };
      // Loaded illustrations are kept by reference, so rebuilding the preview does not refetch.
      const rawLoad = makeLoad(api);
      const sources = new Map();
      io.load = id => {
        if (!sources.has(id)) sources.set(id, rawLoad(id).catch(error => { sources.delete(id); throw error; }));
        return sources.get(id);
      };
      const touch = () => { feedback.hidden = true; status.hidden = true; dirty.hidden = false; paintPreview(); };

      const rail = h('div', { class: 'onb-edit-rail', role: 'tablist', 'aria-label': '章节顺序' });
      const stepsBox = h('div', { class: 'onb-edit-steps' });
      const chapterHead = h('div', { class: 'onb-edit-chapter-head' });
      const previewSteps = h('div', { class: 'onb-preview-steps' });
      const previewPanel = h('div', { class: 'onb-preview-body', 'data-onb': 'preview' }, previewSteps);

      const saveButton = h('button', { type: 'button', class: 'btn btn-primary' }, '保存');
      const cancelButton = h('button', { type: 'button', class: 'btn btn-secondary', onclick: close }, '取消');
      const restoreButton = armed('恢复内置模板', '确认恢复', '放弃全部修改并填入内置模板', () => {
        if (!defaults.chapters.length) { warn('内置模板未随内容返回，无法恢复。'); return; }
        const fresh = copy(defaults);
        doc.status_url = fresh.status_url;
        doc.chapters = fresh.chapters;
        state.chapter = 0;
        paintAll();
        touch();
        note('已填入内置模板，保存后生效。');
      }, 'btn btn-ghost btn-sm onb-restore');
      footer.replaceChildren(restoreButton, h('span', { class: 'onb-footer-space' }), cancelButton, saveButton);

      function chapterAt() { return doc.chapters[Math.max(0, Math.min(state.chapter, doc.chapters.length - 1))]; }
      // Only an upload in flight holds the save: it would otherwise persist a step whose
      // picture the server never received.
      function paintBusy() {
        saveButton.disabled = state.saving || state.busy > 0;
      }
      rail.addEventListener('keydown', event => {
        const items = [...rail.querySelectorAll('.onb-edit-rail-item')];
        const currentIndex = items.indexOf(document.activeElement);
        if (currentIndex < 0 || !items.length) return;
        const next = event.key === 'Home' ? 0 : event.key === 'End' ? items.length - 1 : event.key === 'ArrowDown' || event.key === 'ArrowRight' ? (currentIndex + 1) % items.length : event.key === 'ArrowUp' || event.key === 'ArrowLeft' ? (currentIndex - 1 + items.length) % items.length : -1;
        if (next < 0) return;
        event.preventDefault();
        state.chapter = next; paintAll();
        rail.querySelectorAll('.onb-edit-rail-item')[next]?.focus();
      });
      function paintRail() {
        rail.replaceChildren(...doc.chapters.map((chapter, n) => h('div', { class: `onb-edit-rail-row${n === state.chapter ? ' is-active' : ''}` },
          h('button', {
            type: 'button', class: 'onb-edit-rail-item', role: 'tab', 'aria-selected': String(n === state.chapter), tabIndex: n === state.chapter ? 0 : -1,
            onclick: () => { state.chapter = n; paintAll(); },
          }, h('span', { class: 'onb-rail-name', text: chapter.title.trim() || '未命名章节' }), h('span', { class: 'onb-rail-count', text: `${chapter.steps.length} 步` })),
          h('span', { class: 'onb-edit-rail-order' },
            h('button', { type: 'button', class: 'onb-mini', 'aria-label': `上移章节「${chapter.title.trim() || '未命名章节'}」`, disabled: n === 0, onclick: () => { [doc.chapters[n - 1], doc.chapters[n]] = [doc.chapters[n], doc.chapters[n - 1]]; state.chapter = n - 1; paintAll(); touch(); } }, icon('up', 'onb-icon onb-icon-tiny')),
            h('button', { type: 'button', class: 'onb-mini', 'aria-label': `下移章节「${chapter.title.trim() || '未命名章节'}」`, disabled: n === doc.chapters.length - 1, onclick: () => { [doc.chapters[n + 1], doc.chapters[n]] = [doc.chapters[n], doc.chapters[n + 1]]; state.chapter = n + 1; paintAll(); touch(); } }, icon('down', 'onb-icon onb-icon-tiny'))))));
        const full = doc.chapters.length >= CHAPTER_MAX;
        rail.append(h('button', { type: 'button', class: 'btn btn-secondary btn-sm onb-edit-add-chapter', disabled: full, onclick: () => {
          doc.chapters.push({ id: newChapterId(doc.chapters.map(chapter => chapter.id)), title: '', steps: [{ kind: 'step', title: '', text: '', image: '', caption: '' }] });
          state.chapter = doc.chapters.length - 1;
          paintAll(); touch();
          chapterHead.querySelector('input')?.focus();
        } }, icon('plus', 'onb-icon onb-icon-small'), full ? `添加章节（最多 ${CHAPTER_MAX} 章）` : '添加章节'));
      }
      function statusField() {
        const input = h('input', { class: 'input', id: 'onb-status-url', value: doc.status_url, placeholder: 'https://status.example.com', autocomplete: 'off', spellcheck: 'false', oninput: () => { doc.status_url = input.value.trim(); touch(); } });
        return h('div', { class: 'helper-native-field' }, h('label', { class: 'input-label', for: input.id }, '独立状态页地址（可选）'),
          input, h('small', { class: 'input-hint' }, '完整的 https 地址；填写后用户可在本章打开该外部状态页。'));
      }
      function paintHead() {
        const chapter = chapterAt();
        if (!chapter) { chapterHead.replaceChildren(); return; }
        const title = h('input', { class: 'input', id: `onb-chapter-title-${chapter.id}`, value: chapter.title, maxlength: String(CHAPTER_TITLE_MAX), oninput: () => { chapter.title = title.value; paintRailTitles(); touch(); } });
        chapterHead.replaceChildren(...[
          h('div', { class: 'helper-native-field' }, h('label', { class: 'input-label', for: title.id }, '章节标题'), title),
          chapter.id === 'status' ? statusField() : null,
          h('div', { class: 'onb-edit-chapter-tools' }, doc.chapters.length <= 1
            ? h('small', { class: 'input-hint', text: '至少保留一章。' })
            : armed('删除本章', '确认删除', '删除当前章节及其全部步骤', () => {
              const at = doc.chapters.indexOf(chapter);
              doc.chapters.splice(at, 1);
              state.chapter = Math.min(at, doc.chapters.length - 1);
              paintAll(); touch();
              rail.querySelectorAll('.onb-edit-rail-item')[state.chapter]?.focus();
            }, 'btn btn-ghost btn-sm onb-mini-danger')),
        ].filter(Boolean));
      }
      function paintRailTitles() {
        [...rail.querySelectorAll('.onb-rail-name')].forEach((node, n) => { node.textContent = doc.chapters[n]?.title.trim() || '未命名章节'; });
      }
      function stepCard(chapter, step, m) {
        const editor = window.helperGuideSteps?.edit ? window.helperGuideSteps.edit(step, io, () => touch()) : h('p', { class: 'helper-native-message error' }, '教程编辑组件未加载');
        const reorder = h('span', { class: 'onb-edit-step-order' },
          h('button', { type: 'button', class: 'onb-mini', 'aria-label': `上移第 ${m + 1} 步`, disabled: m === 0, onclick: () => { [chapter.steps[m - 1], chapter.steps[m]] = [chapter.steps[m], chapter.steps[m - 1]]; paintSteps(); touch(); focusOrder(m - 1); } }, icon('up', 'onb-icon onb-icon-tiny')),
          h('button', { type: 'button', class: 'onb-mini', 'aria-label': `下移第 ${m + 1} 步`, disabled: m === chapter.steps.length - 1, onclick: () => { [chapter.steps[m + 1], chapter.steps[m]] = [chapter.steps[m], chapter.steps[m + 1]]; paintSteps(); touch(); focusOrder(m + 1); } }, icon('down', 'onb-icon onb-icon-tiny')));
        const remove = armed('移除', '确认移除', `移除第 ${m + 1} 步`, () => {
          chapter.steps.splice(m, 1);
          paintSteps(); paintRail(); touch();
          stepsBox.querySelector(`[data-onb-step="${Math.min(m, chapter.steps.length - 1)}"] input`)?.focus();
        });
        return h('article', { class: 'onb-edit-step', 'data-onb-step': String(m), 'aria-label': `第 ${m + 1} 步` },
          h('div', { class: 'onb-edit-step-head' }, h('span', { class: 'onb-edit-step-no', text: `第 ${m + 1} 步` }), h('span', { class: 'onb-edit-step-tools' }, reorder, remove)),
          editor);
      }
      function focusOrder(m) {
        stepsBox.querySelector(`[data-onb-step="${Math.max(0, Math.min(m, chapterAt().steps.length - 1))}"] .onb-mini`)?.focus();
      }
      function paintSteps() {
        const chapter = chapterAt();
        if (!chapter) { stepsBox.replaceChildren(); return; }
        stepsBox.replaceChildren(...chapter.steps.map((step, m) => stepCard(chapter, step, m)),
          h('div', { class: 'onb-edit-add' },
            h('button', { type: 'button', class: 'btn btn-secondary btn-sm', disabled: chapter.steps.length >= STEP_MAX, onclick: () => {
              chapter.steps.push({ kind: 'step', title: '', text: '', image: '', caption: '' });
              paintSteps(); paintRail(); touch();
              stepsBox.querySelector(`[data-onb-step="${chapter.steps.length - 1}"] input`)?.focus();
            } }, icon('plus', 'onb-icon onb-icon-small'), `添加步骤${chapter.steps.length >= STEP_MAX ? `（最多 ${STEP_MAX} 步）` : ''}`)));
      }
      // The preview is the reader's layout of the chapter being edited, links excluded: the
      // administrator judges the steps, not entries their own server may or may not publish.
      function paintPreview() {
        const chapter = chapterAt();
        if (!chapter || !previewPanel.isConnected) return;
        previewSteps.replaceChildren(h('h2', { class: 'onb-panel-title', text: chapter.title.trim() || '未命名章节' }),
          h('ol', { class: 'onb-steps' }, chapter.steps.map(step => h('li', { class: 'onb-step' },
            window.helperGuideSteps?.render ? window.helperGuideSteps.render(step, io) : h('div', { class: 'onb-step-missing' }, '教程组件未加载')))));
      }
      function paintAll() {
        state.chapter = Math.max(0, Math.min(state.chapter, doc.chapters.length - 1));
        paintRail(); paintHead(); paintSteps(); paintPreview();
      }
      saveButton.addEventListener('click', async () => {
        if (saveButton.disabled) return;
        const problem = validateDocument(doc);
        if (problem) { warn(problem); return; }
        feedback.hidden = true; status.hidden = true;
        const submitted = compact(doc);
        state.saving = true; paintBusy();
        try {
          const saved = await api('/guide', 'PUT', submitted, { headers: { 'If-Match': state.saved }, etag: true });
          if (!current()) return;
          // Never adopt a revision fetched separately: it might belong to a later edit by another admin.
          if (!saved?.etag) { warn('保存响应缺少版本信息，请重新打开编辑器查看最新内容。'); return; }
          state.saved = saved.etag;
          if (JSON.stringify(compact(doc)) !== JSON.stringify(submitted)) {
            note('已保存提交时的内容，后续更改尚未保存。'); return;
          }
          dirty.hidden = true;
          note('已保存。用户端「使用前必读」使用新内容；菜单是否显示仍由功能开关控制。');
        } catch (error) {
          if (!current()) return;
          const message = error?.message || '保存未完成，请稍后重试。';
          warn(/412|409|冲突|变更|过期|重新/i.test(message) ? `${message} 内容可能已被其他操作修改：请关闭后重新打开编辑，对照最新内容再改。` : message);
        } finally { state.saving = false; if (current()) paintBusy(); }
      });
      body.replaceChildren(
        h('div', { class: 'onb-edit' },
          h('div', { class: 'onb-edit-form' },
            h('p', { class: 'helper-native-message', text: '默认包含密钥、充值、状态、模型与报错五章；可以添加、删除、调序，每章至少一步，最多 12 章。标题与图注按纯文本展示，步骤说明支持加粗、斜体、行内代码和列表。' }),
            payload.guide_public === true ? h('p', { class: 'notice warning' }, '免登录访问已开启。保存后，任何人都能通过公开链接看到更新的正文、截图和状态页地址。') : null,
            feedback, status,
            h('div', { class: 'onb-edit-columns' }, rail, h('div', { class: 'onb-edit-main' }, chapterHead, stepsBox))),
          h('aside', { class: 'onb-preview', 'aria-label': '预览' },
            h('div', { class: 'helper-native-preview-title' }, '预览 · 用户看到的内容'),
            h('div', { class: 'helper-native-preview' }, previewPanel))));
      paintAll();
    }
    return done;
  }

  window.helperOnboarding = { render, edit };
})();
