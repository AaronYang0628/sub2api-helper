/* One picture-text guide step, shared by the per-group key guide dialogs and the
 * site's first-use handbook: render() for readers, edit() for administrators and
 * validate() mirroring helper/guide_images.py's GuideStep, so a problem shows before
 * the request. Vanilla DOM only: text always goes in through textContent, and nothing
 * here reads a key, a token, a URL query or credentials of any kind.
 *
 * Step text is verbatim unless the host explicitly opts in: io.renderText(text, h) may
 * build whitelist nodes for the reader, and io.markdownTools/markdownHint/markdownPlaceholder
 * decorate the editor's 说明 field. Without them the step stays plain text end to end,
 * which is what the per-group key guides keep.
 *
 * A step is {kind: 'step', title, text, image, caption}: the title is trimmed 1..60
 * visible characters, the text at most 2000, the caption at most 200, and text or image
 * is required. The image is '', 'builtin:<slug>' of a whitelist (served as a local
 * webp next to this script), or the opaque 32-hex id of an upload the host's io.load
 * resolves. Untrusted references are never echoed into URLs, markup or messages.
 */
'use strict';
(() => {
  if (window.helperGuideSteps) return;
  const BUILTINS = new Set(['keys', 'topup', 'redeem', 'status', 'models', 'errors', 'error-detail', 'claude', 'codex', 'gemini', 'opencode']);
  const UPLOADED = /^[0-9a-f]{32}$/;
  const BUILTIN_REF = /^builtin:([a-z-]+)$/;
  // The production native bundle sits above static/. In the portal, console and Pages
  // both scripts and illustrations are already in the same assets directory.
  const SCRIPT_SRC = document.currentScript?.src || '';
  const CONTROL = /[\p{Cc}\p{Cf}\p{Cs}]/u;
  const PATHS = {
    x: 'M6 18L18 6M6 6l12 12',
    photo: 'M3.75 5.25h16.5a1.5 1.5 0 0 1 1.5 1.5v10.5a1.5 1.5 0 0 1 -1.5 1.5H3.75a1.5 1.5 0 0 1 -1.5 -1.5V6.75a1.5 1.5 0 0 1 1.5 -1.5z M8.625 9a1.125 1.125 0 1 1 0 2.25 1.125 1.125 0 0 1 0 -2.25z M2.25 17.25l4.5 -4.5a1.5 1.5 0 0 1 2.121 0l3.379 3.379m1.5 -1.5 1.875 -1.875a1.5 1.5 0 0 1 2.121 0l4.004 4.004',
  };
  const NOTES = { loading: '图片加载中…', failed: '图片加载失败，请稍后再试', broken: '图片无法显示', invalid: '图片引用无效', empty: '还没有配图' };

  function h(tag, properties, ...children) {
    const node = document.createElement(tag);
    for (const [name, value] of Object.entries(properties || {})) {
      if (value === undefined || value === null || value === false) continue;
      if (name === 'class') node.className = value;
      else if (name === 'text') node.textContent = value;
      else if (name.startsWith('on')) node.addEventListener(name.slice(2), value);
      else if (['value', 'checked', 'disabled', 'hidden', 'readOnly', 'tabIndex', 'rows'].includes(name)) node[name] = value;
      else node.setAttribute(name, String(value));
    }
    for (const child of children.flat(Infinity)) if (child !== null && child !== undefined && child !== false) node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    return node;
  }
  function icon(name, className = 'gh-step-icon') {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    for (const [key, value] of Object.entries({ viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', 'stroke-width': '1.5', 'stroke-linecap': 'round', 'stroke-linejoin': 'round', class: className, 'aria-hidden': 'true' })) svg.setAttribute(key, value);
    const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    path.setAttribute('d', PATHS[name]); svg.append(path); return svg;
  }
  const str = value => typeof value === 'string' ? value : '';
  const alive = io => typeof io.current === 'function' ? io.current() : true;

  function builtinURL(slug) {
    // Only whitelist slugs ever reach the path; anything else was refused before this call.
    try {
      const script = new URL(SCRIPT_SRC || document.baseURI);
      const sub = script.pathname === '/_helper/native.js' ? 'static/guides/' : 'guides/';
      const target = new URL(`${sub}${slug}.webp`, script);
      // The page's own script carries the build's content hash; reuse it so the picture is cached for good.
      const version = script.searchParams.get('v');
      if (version && /^[0-9a-f]{12}$/.test(version)) target.searchParams.set('v', version);
      return target.href;
    } catch (_) { return ''; }
  }
  // What a step's image field means: nothing, a built-in illustration, an upload the host
  // resolves, or garbage (a damaged document) that is shown as a note and never dereferenced.
  function reference(image) {
    const value = str(image);
    if (!value) return { kind: 'none', raw: '' };
    const builtin = value.match(BUILTIN_REF);
    if (builtin && BUILTINS.has(builtin[1])) return { kind: 'builtin', raw: value, slug: builtin[1] };
    if (UPLOADED.test(value)) return { kind: 'uploaded', raw: value, id: value };
    return { kind: 'invalid', raw: value };
  }
  // Exactly what the image pipeline can produce is handed to the decoder: a raster data URI
  // within the upload budget or a static illustration on this very origin.
  function safeSource(src) {
    if (typeof src !== 'string' || !src || src.length > 8 * 1024 * 1024) return '';
    if (/^data:image\/(png|jpeg|webp);base64,[a-z0-9+/]+={0,2}$/i.test(src)) return src;
    try {
      const url = new URL(src, location.href);
      if ((url.protocol === 'https:' || url.protocol === 'http:') && url.origin === location.origin) return url.href;
    } catch (_) { /* fall through */ }
    return '';
  }

  // ---- Click-to-zoom ------------------------------------------------------------------------------
  // One overlay at a time. It is appended inside the dialog the step lives in when there is one,
  // so it never escapes the modal it was opened from; Escape, the backdrop and the close button
  // all close it, and the focus goes back to the thumbnail that opened it.
  function zoomOpen(src, caption, trigger) {
    const source = safeSource(src);
    if (!source || !trigger.isConnected) return;
    const image = h('img', { class: 'gh-step-zoom-image', referrerpolicy: 'no-referrer', src: source, alt: caption || '教程插图', draggable: 'false' });
    const frame = h('div', { class: 'gh-step-zoom-frame' }, image);
    image.addEventListener('error', () => frame.replaceChildren(h('p', { class: 'gh-step-zoom-failed', role: 'note', text: NOTES.broken })));
    const close = h('button', { type: 'button', class: 'gh-step-zoom-close', 'aria-label': '关闭大图' }, icon('x'));
    const overlay = h('div', { class: 'gh-step-zoom', role: 'dialog', 'aria-modal': 'true', 'aria-label': '查看大图' }, close, frame,
      caption ? h('p', { class: 'gh-step-zoom-caption', text: caption }) : null);
    const dismiss = () => {
      overlay.remove();
      if (trigger.isConnected) trigger.focus({ preventScroll: true });
    };
    close.addEventListener('click', dismiss);
    overlay.addEventListener('click', event => { if (event.target === overlay) dismiss(); });
    overlay.addEventListener('keydown', event => {
      if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); dismiss(); }
      if (event.key === 'Tab') { event.preventDefault(); close.focus(); }
    });
    // The upstream shell must retain its sole .modal-content child. Keep the zoom in the
    // step instead, so removing the guide also discards any private image and focus target.
    trigger.after(overlay);
    close.focus({ preventScroll: true });
  }

  // ---- The image figure, shared by render() and the editor's preview -------------------------------
  // io.load answers {src} for an upload; built-ins are plain static files. Whatever the state of
  // the network or the document, the step's text and caption stay readable: a failed image is a
  // note in the shape of the picture, never a broken frame or an exception.
  function note(kind, role = 'note') {
    return h('span', { class: `gh-step-note gh-step-note-${kind}`, role: kind === 'loading' ? 'status' : role }, icon('photo', 'gh-step-icon gh-step-note-icon'), NOTES[kind] || kind);
  }
  function figure(ref, caption, io, label) {
    const button = h('button', {
      type: 'button', class: 'gh-step-image-button', 'aria-label': label,
      // Only a validated reference is ever written into markup: a damaged document's garbage
      // stays out of every attribute, URL and message.
      ...(ref.kind === 'builtin' || ref.kind === 'uploaded' ? { 'data-guide-zoom': ref.raw } : {}),
      ...(caption ? { 'data-guide-caption': caption } : {}),
    });
    const box = h('figure', { class: 'gh-step-figure' }, button);
    if (caption) box.append(h('figcaption', { class: 'gh-step-caption', text: caption }));
    const fail = kind => button.replaceChildren(note(kind));
    const paint = src => {
      const source = safeSource(src);
      if (!source) { fail('broken'); return; }
      const image = h('img', { class: 'gh-step-image', referrerpolicy: 'no-referrer', src: source, alt: caption || label, loading: 'lazy', draggable: 'false' });
      image.addEventListener('error', () => { if (image.isConnected) fail('broken'); });
      button.replaceChildren(image);
      button.disabled = false;
    };
    button.addEventListener('click', event => {
      // Hosts that delegate their own lightbox from a container (data-guide-zoom) see no event:
      // this step's own zoom already opened, so the picture enlarges exactly once either way.
      event.stopPropagation();
      const image = button.querySelector('img');
      if (image) zoomOpen(image.currentSrc || image.src, caption, button);
    });
    if (ref.kind === 'invalid') { button.disabled = true; fail('invalid'); return box; }
    button.disabled = true;
    button.replaceChildren(note('loading'));
    if (ref.kind === 'builtin') {
      const src = builtinURL(ref.slug);
      if (src) paint(src); else fail('broken');
      return box;
    }
    if (typeof io.load !== 'function') { fail('failed'); return box; }
    // A pending upload can change the document; a read-only thumbnail cannot block saving.
    Promise.resolve().then(() => io.load(ref.id)).then(body => {
      if (!alive(io) || !button.isConnected) return;
      paint(typeof body?.src === 'string' ? body.src : '');
    }, () => {
      if (!alive(io) || !button.isConnected) return;
      fail('failed');
    });
    return box;
  }

  // ---- What a reader sees --------------------------------------------------------------------------
  // The text stays plain unless the host hands in an explicit io.renderText callback (the 使用前必读
  // handbook's safe Markdown subset). The callback must build whitelist nodes itself; anything it
  // does not return or that throws falls back to the verbatim text, and nothing here ever parses HTML.
  function render(step, io) {
    io = io && typeof io === 'object' ? io : {};
    const root = h('div', { class: 'gh-step', 'data-gh-step': 'reader' });
    const title = str(step?.title).trim();
    const text = str(step?.text);
    const caption = str(step?.caption).trim();
    const ref = reference(step?.image);
    const plain = () => h('p', { class: 'gh-step-text', text });
    const rich = () => {
      if (typeof io.renderText !== 'function') return plain();
      try {
        const node = io.renderText(text, h);
        return node instanceof Node ? node : plain();
      } catch (_) { return plain(); }
    };
    if (title) root.append(h('h3', { class: 'gh-step-title', text: title }));
    if (text.trim()) root.append(rich());
    if (ref.kind !== 'none') root.append(figure(ref, caption, io, title ? `放大图片：${title}` : '放大图片'));
    if (!title && !text.trim() && ref.kind === 'none') root.append(h('p', { class: 'gh-step-empty', role: 'note', text: '此步骤还没有内容' }));
    return root;
  }

  // ---- What an administrator edits ------------------------------------------------------------------
  // The step object passed in is mutated in place and changed() is called after every edit; order
  // and removal of the step itself belong to the host, not to this card.
  function edit(step, io, changed) {
    io = io && typeof io === 'object' ? io : {};
    const touch = typeof changed === 'function' ? changed : () => {};
    step.kind = 'step';
    for (const key of ['title', 'text', 'image', 'caption']) if (typeof step[key] !== 'string') step[key] = str(step[key]);
    let sequence = 0;
    const uid = prefix => `gh-step-${prefix}-${++sequence}-${Math.random().toString(36).slice(2, 8)}`;
    const field = (label, control, hint) => {
      control.id = uid('field');
      return h('div', { class: 'gh-step-field' }, h('label', { class: 'input-label', for: control.id }, label), control, hint ? h('small', { class: 'input-hint' }, hint) : null);
    };
    const rows = value => Math.min(10, Math.max(3, value.split('\n').length + 1));
    // Only hosts that render a text subset (the handbook, via io.renderText + io.markdownTools)
    // decorate the 说明 field; the toolbar, its behavior and the hint belong to the host, so the
    // shared editor (and the native key-guide bundle) carries none of the markup logic.
    const markdown = typeof io.renderText === 'function' && typeof io.markdownTools === 'function';
    const title = h('input', { class: 'input', value: str(step.title), placeholder: '这一步做什么，例如：创建密钥', autocomplete: 'off', oninput: () => { step.title = title.value; touch(); } });
    const sync = () => { step.text = text.value; text.rows = rows(text.value); touch(); };
    const text = h('textarea', {
      class: 'input gh-step-text-input', value: str(step.text), rows: rows(str(step.text)), oninput: sync,
      placeholder: markdown && typeof io.markdownPlaceholder === 'string' ? io.markdownPlaceholder : '要做什么、怎么做；保留换行，按纯文本显示。',
    });
    const textField = markdown ? (() => {
      text.id = uid('field');
      let tools = null;
      try {
        const made = io.markdownTools(text, sync, io, h);
        if (made instanceof Node) tools = made;
      } catch (_) { /* a broken host helper must never break editing */ }
      const hint = typeof io.markdownHint === 'string' ? io.markdownHint : '';
      return h('div', { class: 'gh-step-field' },
        h('div', { class: 'onb-md-head' }, h('label', { class: 'input-label', for: text.id }, '说明'), tools),
        text,
        hint ? h('small', { class: 'input-hint' }, hint) : null);
    })() : field('说明', text);
    const caption = h('input', { class: 'input', value: str(step.caption), placeholder: '图片下方的小字说明（可选）', autocomplete: 'off', oninput: () => { step.caption = caption.value; touch(); } });

    const picker = h('input', { type: 'file', accept: 'image/png,image/jpeg,image/webp', hidden: true, 'aria-hidden': 'true', tabIndex: -1 });
    const preview = h('div', { class: 'gh-step-preview' });
    const upload = h('button', { type: 'button', class: 'btn btn-secondary btn-sm' }, '上传图片');
    // Removing the image asks for a second click on the same button, like the key-guide editor.
    let armedTimer = 0;
    const remove = h('button', { type: 'button', class: 'btn btn-secondary btn-sm gh-step-remove-image', onclick: () => {
      if (remove.dataset.armed) {
        clearTimeout(armedTimer); delete remove.dataset.armed; remove.textContent = '移除图片';
        step.image = '';
        touch(); paintImage();
        return;
      }
      remove.dataset.armed = 'true'; remove.textContent = '确认移除';
      armedTimer = setTimeout(() => { if (remove.isConnected) { delete remove.dataset.armed; remove.textContent = '移除图片'; } }, 4000);
    } }, '移除图片');

    let uploads = 0;
    const paintButtons = () => {
      const busy = uploads > 0;
      upload.disabled = busy || typeof io.upload !== 'function';
      upload.textContent = busy ? '正在上传…' : step.image ? '更换图片' : '上传图片';
      remove.disabled = busy;
      remove.hidden = !step.image;
    };
    function paintImage() {
      clearTimeout(armedTimer); delete remove.dataset.armed; remove.textContent = '移除图片';
      const ref = reference(step.image);
      preview.replaceChildren();
      if (ref.kind === 'none') {
        preview.append(h('div', { class: 'gh-step-preview-empty' }, icon('photo', 'gh-step-icon gh-step-note-icon'), h('span', { class: 'gh-step-note', text: NOTES.empty })));
      } else {
        preview.append(figure(ref, str(step.caption).trim(), io, '预览图片'));
      }
      paintButtons();
    }
    async function uploadFile(file) {
      if (!(file instanceof Blob)) return;
      if (file.type && !file.type.startsWith('image/')) { io.error?.('请选择 PNG、JPEG 或 WebP 图片'); return; }
      if (typeof io.upload !== 'function') { io.error?.('当前环境不支持上传图片'); return; }
      if (uploads > 0) return;
      uploads++;
      io.busy?.(1);
      paintButtons();
      try {
        const result = await io.upload(file);
        const id = result && typeof result.id === 'string' ? result.id : '';
        if (!UPLOADED.test(id)) throw new Error('上传响应不完整');
        step.image = id;
        touch();
        if (alive(io)) paintImage();
      } catch (error) {
        if (alive(io)) io.error?.(error?.message || '图片上传失败，请稍后重试');
      } finally {
        uploads--;
        io.busy?.(-1);
        if (alive(io)) paintButtons();
      }
    }
    picker.addEventListener('change', () => {
      const file = picker.files?.[0];
      picker.value = '';
      if (file) uploadFile(file);
    });
    upload.addEventListener('click', () => picker.click());

    const root = h('div', { class: 'gh-step-edit', 'data-gh-step': 'editor' },
      field('步骤标题', title),
      textField,
      h('div', { class: 'gh-step-field' },
        h('span', { class: 'input-label' }, '配图'),
        preview,
        field('图注（可选）', caption),
        h('div', { class: 'gh-step-actions' }, upload, remove, picker),
        h('small', { class: 'input-hint' }, '可粘贴截图或上传 PNG、JPEG、WebP（最多 2 MiB）。请先遮住密钥和个人信息。')));
    // A pasted screenshot belongs to this step even while a text field has the focus; pasting
    // text into the inputs is never touched.
    root.addEventListener('paste', event => {
      const items = event.clipboardData?.items;
      if (!items) return;
      for (const item of items) {
        if (item.kind !== 'file' || !item.type.startsWith('image/')) continue;
        const file = item.getAsFile();
        if (!file) continue;
        event.preventDefault();
        uploadFile(file);
        return;
      }
    });
    paintImage();
    return root;
  }

  // ---- The same rules as helper/guide_images.py's GuideStep -----------------------------------------
  function unseen(value, multiline) {
    for (const char of value) {
      if (!CONTROL.test(char)) continue;
      if (multiline && (char === '\n' || char === '\t' || /\p{Cf}/u.test(char))) continue;
      return true;
    }
    return false;
  }
  function validate(step) {
    if (!step || typeof step !== 'object') return '步骤内容不完整';
    const title = str(step.title);
    if (!title.trim() || [...title.trim()].length > 60 || unseen(title, false)) return '步骤标题须为 1 至 60 个可见字符';
    const text = str(step.text);
    if ([...text].length > 2000) return '步骤说明不能超过 2000 个字符';
    if (unseen(text, true)) return '步骤说明只能包含可见字符、换行和制表符';
    const caption = str(step.caption);
    if ([...caption].length > 200) return '图片说明不能超过 200 个字符';
    if (unseen(caption, true)) return '图片说明只能包含可见字符、换行和制表符';
    const ref = reference(step.image);
    if (ref.kind === 'invalid') return '图片须为内置插图或已上传图片的引用';
    if (!text.trim() && ref.kind === 'none') return '步骤需要说明文字或图片';
    return '';
  }

  window.helperGuideSteps = { render, edit, validate, builtins: Object.freeze([...BUILTINS]) };
})();
