/* Read-only generated-work gallery. Model markup is never inserted into the
 * application document. Previews run in opaque, script-free sandboxed frames. */
'use strict';
(() => {
  const PREFIX = '<!doctype html><html><head><meta charset="UTF-8"><meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; img-src data:; script-src \'none\'; frame-src \'none\'; connect-src \'none\'; object-src \'none\'; form-action \'none\'; base-uri \'none\'"><meta name="referrer" content="no-referrer"><meta name="viewport" content="width=device-width,initial-scale=1"><style>html,body{margin:0;min-height:100%;max-width:100%;overflow-x:hidden}body{font-family:system-ui,sans-serif}img,svg{max-width:100%}body>svg:only-child{display:block;width:100%;height:100vh}</style></head><body>';
  const IMAGE_TYPES = new Set(['image/png', 'image/jpeg', 'image/webp', 'image/gif']);
  const STATUS_LABELS = new Map(Object.entries({ queued: '排队中', running: '生成中', success: '已完成', partial: '部分完成', failed: '失败', interrupted: '已中断' }));
  const PLATFORMS = new Set(['anthropic', 'openai', 'gemini', 'antigravity', 'grok', 'kimi', 'zhipu', 'deepseek', 'minimax', 'composite']);
  const platformClass = value => PLATFORMS.has(str(value).toLowerCase()) ? str(value).toLowerCase() : 'default';
  const str = value => value === undefined || value === null ? '' : String(value);
  // A level is shown as it was sent to the gateway, never translated: ``default`` is not a value
  // but the absence of the parameter, and a stored legacy ``none`` reads as ``none``.
  function effortLabel(effort) {
    if (effort === undefined || effort === null || effort === '') return '';
    return effort === 'default' ? '思考强度：不传参数' : `思考强度：${str(effort).slice(0, 40)}`;
  }
  function modelSettings(model, effort) { return [str(model), effortLabel(effort)].filter(Boolean).join(' · '); }
  function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) {
      if (value === undefined || value === null || value === false) continue;
      if (key === 'class') node.className = value;
      else if (key === 'disabled' || key === 'hidden') node[key] = value;
      else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
      else node.setAttribute(key, value === true ? '' : String(value));
    }
    for (const child of children.flat(Infinity)) if (child !== null && child !== undefined && child !== false) node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    return node;
  }
  function button(text, action, classes = 'btn btn-secondary btn-sm') { return el('button', { type: 'button', class: classes, onclick: action }, text); }
  function validId(value) { const text = str(value); return /^[1-9][0-9]*$/.test(text) && Number.isSafeInteger(Number(text)) ? text : null; }
  function loading(label, compact = false) {
    return el('div', { class: compact ? 'helper-gallery-placeholder helper-gallery-waiting' : 'loading', role: 'status', 'aria-label': label },
      el('span', { class: 'spinner', 'aria-hidden': 'true' }), compact ? null : label);
  }
  const activeStatus = status => status === 'queued' || status === 'running';
  const terminal = error => [401, 403, 404, 409].includes(error?.status);
  const revisionOK = value => typeof value === 'string' && /^[a-f0-9]{64}$/i.test(value);

  // Guard both fetch and body consumption. An adapter that cannot abort still cannot hold
  // the view busy, or paint a late response after the view has been closed or superseded.
  // The deadline shares the controller but uses a sentinel reason: a timeout is a normal
  // failure the reader must surface, never the silent drop a lifecycle cancellation is.
  const TIMEOUT = Symbol('read-timeout');
  const cancelled = controller => controller.signal.aborted && controller.signal.reason !== TIMEOUT;
  // Whether the race or the adapter's own abort surfaced first, a deadline expiry is a
  // timeout the reader shows — never an AbortError-shaped cancellation.
  const normalizeFailure = (controller, failure) => controller.signal.reason === TIMEOUT ? new Error('读取超时，请重试。') : failure;
  async function read(request, controller, path, method = 'GET', body) {
    const { signal } = controller;
    let cancel;
    const aborted = new Promise((_, reject) => { cancel = () => reject(signal.reason); });
    signal.addEventListener('abort', cancel, { once: true });
    const deadline = setTimeout(() => controller.abort(TIMEOUT), 30000);
    try { return await Promise.race([request(path, method, body, { signal }), aborted]); }
    finally { clearTimeout(deadline); signal.removeEventListener('abort', cancel); }
  }
  function imageSource(work) {
    const source = str(work.content ?? work.preview), match = source.match(/^data:(image\/(?:png|jpeg|webp|gif));base64,([a-z0-9+/]+={0,2})$/i);
    if (!match || source.length > 3 * 1024 * 1024 || match[2].length % 4) return null;
    const mime = match[1].toLowerCase(), hint = str(work.mime).toLowerCase();
    if (!IMAGE_TYPES.has(mime) || (hint && hint !== mime)) return null;
    const size = match[2].length * 3 / 4 - (match[2].endsWith('==') ? 2 : match[2].endsWith('=') ? 1 : 0);
    if (size > 2 * 1024 * 1024) return null;
    let bytes; try { bytes = atob(match[2]); } catch (_) { return null; }
    const valid = mime === 'image/png' ? bytes.slice(0, 8) === '\x89PNG\r\n\x1a\n'
      : mime === 'image/jpeg' ? bytes.slice(0, 3) === '\xff\xd8\xff'
      : mime === 'image/gif' ? ['GIF87a', 'GIF89a'].includes(bytes.slice(0, 6))
      : bytes.slice(0, 4) === 'RIFF' && bytes.slice(8, 12) === 'WEBP';
    return valid ? source : null;
  }
  function mayDisplay(template) {
    // This is an empty-shell hint for existing works, not a security filter or proof of animation.
    // A stylesheet alone may draw on body or a pseudo-element. Never attach this tree to the page.
    const root = template.content;
    const paint = /(?:^|[;{])(?:background(?:-[a-z-]+)?|border(?:-[a-z-]+)?|outline(?:-[a-z-]+)?|box-shadow|content|list-style(?:-[a-z-]+)?)\s*:/i;
    const hidden = 'defs,symbol,title,desc,pattern,mask,clipPath,filter,script,template';
    const nodes = root.ownerDocument.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
    for (let node; (node = nodes.nextNode());) {
      if (node.nodeType === Node.TEXT_NODE) {
        if (node.textContent.trim() && !node.parentElement?.closest(`${hidden},style`)) return true;
      } else if (node.localName === 'style' && paint.test(node.textContent)) return true;
      else if (!node.closest(hidden) && (node.matches('img,hr,li,details,path,rect,circle,ellipse,line,polyline,polygon,use') || paint.test(node.getAttribute('style') || ''))) return true;
    }
    return false;
  }
  async function prepareInlineImages(template) {
    // A detached template keeps legacy markup inert, including relative image
    // URLs. Only approved data URIs reach the browser's image decoder.
    for (const candidate of template.content.querySelectorAll('picture > source')) candidate.remove();
    await Promise.all([...template.content.querySelectorAll('img')].map(async img => {
      const source = imageSource({ content: img.getAttribute('src') });
      if (source) {
        const probe = new Image();
        probe.src = source;
        try {
          await probe.decode();
          img.removeAttribute('srcset');
          img.setAttribute('src', source);
          return;
        } catch (_) { /* Fall through to a readable placeholder. */ }
      }
      img.replaceWith(el('span', { role: 'note' }, img.alt ? `图片无法显示 · ${img.alt}` : '图片无法显示'));
    }));
    return template.innerHTML;
  }
  function artwork(work, large = false) {
    const content = str(work.content ?? work.preview);
    if (!content) return el('div', { class: 'helper-gallery-placeholder' }, work.status === 'failed' ? '失败' : work.status === 'running' ? '生成中' : work.status === 'interrupted' ? '中断' : large ? '暂无作品内容' : '查看');
    if (['image', 'raster', 'gif'].includes(work.kind)) {
      const source = imageSource(work);
      if (!source) return el('div', { class: 'helper-gallery-placeholder' }, '格式不支持');
      const img = el('img', { src: source, alt: str(work.title) || '模型生成作品', loading: 'lazy', decoding: 'async', referrerpolicy: 'no-referrer' });
      img.addEventListener('error', () => img.replaceWith(el('div', { class: 'helper-gallery-placeholder' }, '图片无法显示')));
      return img;
    }
    if (work.kind === 'text') return el('pre', { class: 'helper-gallery-text-artwork' }, content);
    if (!['html', 'svg'].includes(work.kind)) return el('div', { class: 'helper-gallery-placeholder' }, '无预览');
    if (content.length > (large ? 512 : 128) * 1024) return el('div', { class: 'helper-gallery-placeholder' }, large ? '作品超出预览大小限制' : '点击查看');
    // The server removes these tags. Reject legacy navigation/embedded
    // documents before they are put into a sandboxed preview.
    if (/<\s*(?:meta|base|iframe|frame|frameset|object|embed)\b/i.test(content)) return el('div', { class: 'helper-gallery-placeholder' }, '内容不支持');
    const template = document.createElement('template'); template.innerHTML = content;
    if (!mayDisplay(template)) return el('div', { class: 'helper-gallery-placeholder', role: 'note' }, '该作品没有可安全展示的内容');
    const frame = el('iframe', { class: 'helper-gallery-artwork', sandbox: '', title: str(work.title) || '模型生成作品', tabindex: '-1', referrerpolicy: 'no-referrer', inert: '', loading: large ? 'eager' : 'lazy' });
    const display = value => { frame.srcdoc = PREFIX + value + '</body></html>'; };
    if (/<\s*img\b/i.test(content)) {
      void prepareInlineImages(template).then(display, () => display('<p>作品中的图片无法显示。</p>'));
    } else display(content);
    return frame;
  }
  // The only preview path for generated markup. The administration console borrows it for a
  // test result, so that content never reaches the application document either.
  window.helperGalleryArtwork = artwork;
  window.helperGallery = function helperGallery(container, { request, timezone = 'Asia/Shanghai', settingsUrl, onTest } = {}) {
    if (!(container instanceof Element) || typeof request !== 'function') throw new Error('Gallery requires a container and a request function');
    const BATCH_SIZE = 16, DUE_RETRIES = [15000, 30000], ACTIVE_CAP = 60 * 60 * 1000;
    let destroyed = false, everConnected = container.isConnected, accessRevoked = false;
    let revision = null, nextAt = null, items = null, recheckAt = '';
    let timer = null, clock = null, feedRead = null, refreshPromise = null, batchRead = null, detailRead = null;
    let modal = null, modalWork = null, modalEpoch = 0, cardSequence = 0;
    let pollDelay = 0, pollSince = 0, dueRetries = 0, dueArmedFor = '';
    const rows = new Map(); // config_id -> row. Neither gallery membership nor history is keyed by group alone.
    const thumbs = new Map(); // host element -> backing. Holds no detached works or cross-reader cache.
    const queue = new Set(); // Backings waiting for the next preview batch, in first-seen order.
    let batchActive = false;
    const root = el('section', { class: 'helper-gallery', 'aria-label': '模型生成作品' });
    const next = el('p', { class: 'helper-gallery-info', hidden: true });
    const error = el('div', { class: 'helper-gallery-error', role: 'alert', hidden: true });
    const works = el('div', { class: 'helper-gallery-list' });
    const empty = el('div', { class: 'helper-gallery-empty', role: 'status', hidden: true },
      el('p', {}, '暂无参测结果'), settingsUrl ? el('a', { href: settingsUrl, class: 'btn btn-secondary btn-sm' }, '配置参测来源') : null);
    const initial = loading('正在加载作品…');
    const reload = button('刷新作品', () => refresh('manual'));
    const toolbar = el('div', { class: 'helper-gallery-tools', hidden: true }, next, reload);
    root.append(initial, error, toolbar, works, empty);
    container.replaceChildren(root);
    // A view created detached (a test fixture) still works; once attached, removal ends it.
    const visible = () => !destroyed && (everConnected ? root.isConnected : true) && !document.hidden && !root.closest('details:not([open])');
    function showError(message, retry = true) {
      error.replaceChildren(el('span', {}, message));
      if (retry) error.append(button('重新加载', () => refresh('manual')));
      error.hidden = false;
    }
    // Only recognized failures may speak: the reader's own timeout sentence, the fixed
    // phrases the portal adapter itself produces, and short markup-free HTTP detail text
    // the server chose to send. Network error objects and anything shaped like a URL or
    // payload collapse to a fixed sentence instead of leaking through.
    const KNOWN_MESSAGES = new Set([
      '读取超时，请重试。', '读取超时，请稍后重试。', '连接中断，未能读取完整数据，请重试。',
      '服务器未返回有效 JSON，数据可能不完整，请重试。',
    ]);
    function safeMessage(failure, fallback) {
      const text = typeof failure?.message === 'string' ? failure.message : '';
      if (KNOWN_MESSAGES.has(text)) return text;
      if (!text || text.length > 120 || /[<>{}\[\]\\]|https?:\/\//i.test(text)) return fallback;
      if (!Number.isInteger(failure?.status) || failure.status < 400 || failure.status > 599) return fallback;
      return text;
    }
    function formatDate(value) {
      const date = new Date(value);
      if (!value || !Number.isFinite(date.getTime())) return '时间未知';
      try { return new Intl.DateTimeFormat('zh-CN', { timeZone: timezone, dateStyle: 'medium', timeStyle: 'short', hour12: false }).format(date); } catch (_) { return date.toLocaleString('zh-CN', { hour12: false }); }
    }
    function formatShortTime(value) {
      const date = new Date(value);
      if (!value || !Number.isFinite(date.getTime())) return '历史';
      try { return new Intl.DateTimeFormat('zh-CN', { timeZone: timezone, month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false }).format(date); } catch (_) { return date.toLocaleString('zh-CN', { hour12: false }); }
    }
    function latency(value) { return value !== null && value !== undefined && Number.isFinite(Number(value)) && Number(value) >= 0 ? Number(value) >= 1000 ? `${(Number(value) / 1000).toFixed(1)} 秒` : `${Math.round(Number(value))} ms` : '—'; }
    function statusLabel(value) { return STATUS_LABELS.get(value) || '等待作品'; }
    function statusBadge(status) { return el('span', { class: `pill ${status === 'success' ? 'green' : ['failed', 'interrupted'].includes(status) ? 'red' : 'gray'}` }, statusLabel(status)); }
    function closeModal() {
      modalEpoch++;
      if (detailRead) { detailRead.abort(); detailRead = null; }
      modalWork = null;
      if (modal) { if (modal.open) modal.close(); modal.remove(); modal = null; }
    }
    function updateCountdown() {
      const due = Date.parse(nextAt || '');
      next.hidden = !Number.isFinite(due);
      if (next.hidden) { next.textContent = ''; return; }
      const seconds = Math.ceil((due - Date.now()) / 1000);
      if (seconds <= 0) { next.textContent = '下次生成：等待生成'; return; }
      const hours = Math.floor(seconds / 3600), minutes = Math.floor(seconds % 3600 / 60), rest = seconds % 60;
      next.textContent = `下次生成：${hours ? `${hours}时 ` : ''}${String(minutes).padStart(2, '0')}分 ${String(rest).padStart(2, '0')}秒`;
    }
    function belongsTo(work, source) {
      return work && str(work.config_id) === str(source.config_id) && str(work.group_id) === str(source.group_id);
    }
    function summaryWork(work, source) {
      if (!work || typeof work !== 'object' || !validId(work.id) || !belongsTo(work, source)) return null;
      return work;
    }
    // ---- Preview backings ----------------------------------------------------
    // A backing is the per-work preview state of one thumbnail. Loaded content lives on the
    // backing, never inside the feed item, so neither the row key nor the thumb key shifts
    // when a preview arrives. Content is a pure function of the immutable work summary, so
    // a once-loaded preview never needs reloading while that summary survives.
    function backingKey(configId, workId) { return `${str(configId)}:${str(workId)}`; }
    function pairKey(configId, workId) {
      const config = validId(configId), work = validId(workId);
      return config && work ? backingKey(config, work) : null;
    }
    function previewText(backing) {
      const status = backing.work?.status;
      if (backing.state === 'failed') return '预览失败';
      if (status === 'failed') return '失败';
      if (status === 'running') return '生成中';
      if (status === 'interrupted') return '中断';
      return '查看';
    }
    function renderThumb(backing) {
      if (!backing.stage) return;
      if (backing.state === 'empty' || backing.state === 'needed' || backing.state === 'loading') {
        backing.stage.replaceChildren(loading('正在读取预览', true));
        return;
      }
      if (backing.state === 'loaded') {
        backing.stage.replaceChildren(artwork({ ...backing.work, kind: backing.kind || backing.work.kind, mime: backing.mime || backing.work.mime, preview: backing.preview }, false));
        return;
      }
      backing.stage.replaceChildren(el('div', { class: 'helper-gallery-placeholder' }, previewText(backing)));
    }
    function releaseBacking(backing) {
      if (backing.host) { viewport.unobserve(backing.host); thumbs.delete(backing.host); }
      queue.delete(backing);
      // A revision can remove a participant while its preview is in flight. Keep
      // a mixed batch for surviving siblings, but don't block a later re-selection.
      if (backing.state === 'loading' && ![...thumbs.values()].some(other => other.state === 'loading')) batchRead?.abort();
      backing.state = 'released'; backing.preview = null;
      backing.host = null; backing.stage = null;
    }
    function want(backing) {
      if (destroyed || backing.state !== 'empty') return;
      backing.state = 'needed';
      queue.add(backing);
      schedulePump();
    }
    // The observer reports every visible thumbnail in one callback; deferring the batch to a
    // microtask lets the whole delivery (and the refresh-time resets) merge into one request.
    let pumpQueued = false;
    function schedulePump() {
      if (pumpQueued) return;
      pumpQueued = true;
      queueMicrotask(() => { pumpQueued = false; pump(); });
    }
    // Visible thumbnails merge into one serial batch at a time, primary artwork first.
    // A batch that makes no progress must not be repeated forever: entries it merely
    // defers settle as click-through fallbacks instead of spinning the server.
    function pump() {
      // Previews never overlap an in-flight summary read: the refresh's own completion
      // starts them, so a re-verification always precedes fresh preview traffic.
      if (batchActive || !queue.size || !visible() || accessRevoked || feedRead) return;
      batchActive = true;
      const batch = [...queue].sort((a, b) => Number(b.primary) - Number(a.primary)).slice(0, BATCH_SIZE);
      for (const backing of batch) { queue.delete(backing); backing.state = 'loading'; backing.attempts = (backing.attempts || 0) + 1; renderThumb(backing); }
      const controller = new AbortController();
      batchRead = controller;
      const body = { works: batch.map(backing => ({ config_id: Number(backing.config_id), work_id: Number(backing.work_id) })) };
      const resetEntries = () => {
        // A cancelled batch neither fails nor finishes: entries wait for the next visible pass.
        for (const backing of batch) {
          if (backing.state !== 'loading') continue;
          backing.state = backing.host ? 'needed' : 'empty';
          if (backing.host) queue.add(backing);
          renderThumb(backing);
        }
      };
      (async () => {
        try {
          const data = await read(request, controller, '/gallery/previews', 'POST', body);
          if (batchRead !== controller || cancelled(controller)) resetEntries();
          else applyBatch(batch, data);
        } catch (failure) {
          if (batchRead !== controller || cancelled(controller) || destroyed) {
            resetEntries();
            return;
          }
          failure = normalizeFailure(controller, failure);
          if (terminal(failure)) {
            // Missing individual previews are omitted from a successful batch. An HTTP
            // 404 here instead means the feature is no longer accessible.
            revokeAccess(failure);
          } else {
            // A transient batch failure marks only these thumbnails; everything else stays.
            for (const backing of batch) if (backing.state === 'loading') { backing.state = 'failed'; renderThumb(backing); }
          }
        } finally {
          if (batchRead === controller) batchRead = null;
          batchActive = false;
          pump();
        }
      })();
    }
    function applyBatch(batch, data) {
      if (!data || typeof data !== 'object' || !Array.isArray(data.items) || !Array.isArray(data.deferred)) {
        for (const backing of batch) if (backing.state === 'loading') { backing.state = 'failed'; renderThumb(backing); }
        return;
      }
      const byKey = new Map(batch.map(backing => [backing.key, backing]));
      const deferredKeys = new Set();
      for (const entry of data.deferred) {
        const key = pairKey(entry?.config_id, entry?.work_id);
        if (key) deferredKeys.add(key);
      }
      let progress = false, missing = false;
      const merged = new Set();
      for (const entry of data.items) {
        const key = pairKey(entry?.config_id, entry?.id);
        const backing = key ? byKey.get(key) : null;
        if (!backing || backing.state !== 'loading') continue; // Unknown or stale entries are ignored.
        if (validId(entry.group_id) !== backing.group_id) continue; // Never paint another group's work.
        if (entry.preview !== undefined && entry.preview !== null && typeof entry.preview !== 'string') {
          backing.state = 'failed'; renderThumb(backing); merged.add(key); continue;
        }
        backing.preview = str(entry.preview);
        backing.kind = typeof entry.kind === 'string' ? entry.kind : '';
        backing.mime = typeof entry.mime === 'string' ? entry.mime : '';
        backing.state = 'loaded';
        merged.add(key);
        progress = true;
        renderThumb(backing);
      }
      for (const backing of batch) {
        if (merged.has(backing.key) || backing.state !== 'loading') continue;
        if (deferredKeys.has(backing.key) && progress && (backing.attempts || 0) < 6 && backing.host) {
          backing.state = 'needed';
          queue.add(backing);
        } else {
          backing.state = 'deferred'; // Deferred without progress, over budget, or simply gone: click opens the detail.
          if (!deferredKeys.has(backing.key)) missing = true;
        }
        renderThumb(backing);
      }
      if (missing) recheckFeed();
    }
    // ---- Rows ---------------------------------------------------------------
    function makePendingThumb(status, primary) {
      const cls = primary ? 'helper-gallery-thumb helper-gallery-thumb-primary' : 'helper-gallery-thumb helper-gallery-thumb-mini';
      return el('div', { class: `${cls} helper-gallery-pending`, 'aria-label': statusLabel(status) },
        el('div', { class: 'helper-gallery-thumb-stage' }, el('div', { class: 'helper-gallery-placeholder' }, statusLabel(status))));
    }
    // A backing is the per-work preview state of one thumbnail. Its key is the immutable
    // summary of the work: unchanged thumbnails carry their backing (host, spinner and live
    // sandboxed iframe alike) into a rebuilt row, so a metadata-only refresh never rebuilds
    // or repaints them. Content is a pure function of the work id; a loaded preview is
    // final. The click closure reads ``backing.item``/``backing.siblings`` lazily so a
    // carried-over host always opens against the newest feed data.
    function backingFor(item, work, primary, siblings, reusable, status) {
      const id = validId(work.id);
      const key = backingKey(item.config_id, id);
      // The key is the raw work summary only: the configuration's volatile status merges
      // into the display copy, never into the identity. A task starting or ending must not
      // rebuild the thumbnail of a work that did not change.
      const summaryKey = JSON.stringify(work);
      const old = reusable?.get(key);
      if (old && old.summaryKey === summaryKey) {
        old.item = item; old.siblings = siblings;
        old.work = { ...work, status };
        reusable.delete(key);
        // When a new work arrives, the previous primary can become history without
        // downloading its preview again. Its visual slot may still move in the DOM.
        if (old.primary !== primary) {
          old.primary = primary;
          old.host.classList.toggle('helper-gallery-thumb-primary', primary);
          old.host.classList.toggle('helper-gallery-thumb-mini', !primary);
          const title = str(work.title) || str(work.model) || (primary ? '最新作品' : '历史作品');
          old.host.setAttribute('aria-label', `${primary ? '查看作品' : '查看历史作品'}：${title}`);
        }
        // A carried-over thumbnail keeps its node untouched. Only cheap states (placeholder,
        // spinner) re-render for the merged status; a loaded preview is final for its work id.
        if (old.state !== 'loaded') renderThumb(old);
        return old;
      }
      const backing = {
        key, config_id: str(item.config_id), group_id: str(item.group_id), work_id: id,
        work: { ...work, status }, summaryKey, state: work.has_preview === true ? 'empty' : 'none', preview: null, kind: '', mime: '',
        primary, host: null, stage: null, attempts: 0, item, siblings,
      };
      const stage = el('div', { class: 'helper-gallery-thumb-stage' });
      const title = str(work.title) || str(work.model) || (primary ? '最新作品' : '历史作品');
      const cls = primary ? 'helper-gallery-thumb helper-gallery-thumb-primary' : 'helper-gallery-thumb helper-gallery-thumb-mini';
      const host = el('button', {
        type: 'button',
        class: cls,
        'aria-label': primary ? `查看作品：${title}` : `查看历史作品：${title}`,
        onclick: () => openWork(backing.item, backing.work_id, backing.siblings),
      }, stage);
      backing.host = host; backing.stage = stage;
      thumbs.set(host, backing);
      viewport.observe(host);
      renderThumb(backing);
      return backing;
    }
    function rowParts(item, reusable) {
      // Computes the row's info element and its thumbnail positions without touching the
      // document. A position is [backing, node]; pending placeholders carry no backing.
      const group = validId(item.group_id);
      const work = summaryWork(item.work, item);
      const id = work ? validId(work.id) : null;
      const model = str(work?.model || item.model) || '未指定模型';
      const effort = work?.reasoning_effort ?? item.reasoning_effort;
      const source = str(item.group_name) || str(item.name) || `分组 #${group}`;
      const status = item.status || work?.status;
      const title = str(work?.title) || model;
      const history = (Array.isArray(item.history) ? item.history : [])
        .map(entry => summaryWork(entry, item))
        .filter(Boolean)
        .slice(0, 4);
      const siblings = [...(id ? [work] : []), ...history];
      const serial = ++cardSequence, sourceID = `helper-gallery-source-${serial}`, modelID = `helper-gallery-model-${serial}`;
      const metaTime = work?.created_at || item.created_at;
      const metaLatency = work?.latency_ms;
      const metaTitle = id && work?.title ? el('span', { class: 'helper-gallery-work-title' }, title) : null;
      const effortText = effortLabel(effort);
      const statusBadges = [
        ['queued', 'running'].includes(status) ? statusBadge(status) : null,
        ['failed', 'interrupted'].includes(status) ? statusBadge(status) : null,
      ];
      const info = el('div', { class: 'helper-gallery-row-info' },
        // The model is the headline; its settings sit with time and latency in the quiet meta line.
        el('div', { class: 'helper-gallery-row-head' },
          el('span', { class: `helper-group-badge helper-group-${platformClass(item.platform)}`, id: sourceID }, source),
          el('h3', { class: 'helper-gallery-model', id: modelID }, model),
        ),
        el('div', { class: 'helper-gallery-row-status' },
          statusBadges,
          el('div', { class: 'helper-gallery-meta' },
            effortText ? el('span', { class: 'helper-gallery-effort' }, effortText) : null,
            metaTime ? el('time', { datetime: str(metaTime) }, formatDate(metaTime)) : null,
            el('span', {}, `耗时 ${latency(metaLatency)}`),
            metaTitle,
          ),
        ),
        work?.error ? el('p', { class: 'helper-gallery-card-error' }, str(work.error)) : null,
      );
      const positions = [];
      if (work) {
        const backing = backingFor(item, work, true, siblings, reusable, status);
        positions.push([backing, backing.host]);
      } else {
        positions.push([null, makePendingThumb(status, true)]);
      }
      for (const entry of history) {
        const backing = backingFor(item, entry, false, siblings, reusable, entry.status);
        positions.push([backing, backing.host]);
      }
      return {
        info, positions, source,
        backings: positions.map(([backing]) => backing).filter(Boolean),
        attrs: {
          class: `card helper-gallery-work${id ? '' : ' helper-gallery-pending'}`,
          'data-group-id': group,
          'data-config-id': item.config_id,
          'aria-describedby': `${sourceID} ${modelID}`,
        },
      };
    }
    function syncPositions(container, positions, source) {
      container.setAttribute('aria-label', `${source} 作品缩略图`);
      // Node identity does the comparison: carried-over backings bring the exact same host
      // element, so an unchanged position set performs no DOM operation at all and a live
      // iframe keeps animating. A same-id backing whose summary changed carries a different
      // node and is correctly exchanged. No shortcut keys — they cannot see that exchange.
      const [primary, ...rest] = positions;
      const historyNodes = rest.map(([, node]) => node);
      // The container itself is stable; only its children re-order or exchange. A host
      // already in place is never moved, because moving a live iframe reloads it.
      const desired = [primary[1], ...(historyNodes.length ? [container.querySelector('.helper-gallery-history') || el('div', { class: 'helper-gallery-history', 'aria-label': '最近历史作品' })] : [])];
      desired.forEach((node, index) => {
        if (container.children[index] !== node) container.insertBefore(node, container.children[index] || null);
      });
      while (container.children.length > desired.length) container.lastElementChild.remove();
      const strip = container.querySelector('.helper-gallery-history');
      if (strip) {
        historyNodes.forEach((node, index) => {
          if (strip.children[index] !== node) strip.insertBefore(node, strip.children[index] || null);
        });
        while (strip.children.length > historyNodes.length) strip.lastElementChild.remove();
      }
    }
    function releaseRow(row) {
      for (const backing of row.backings) releaseBacking(backing);
    }
    function draw(data) {
      if (typeof data.timezone === 'string' && data.timezone) timezone = data.timezone;
      initial.remove();
      toolbar.hidden = false;
      error.hidden = true;
      updateCountdown();
      // The whole item is the row key: an unchanged refresh rebuilds nothing. When a row
      // does rebuild, thumbnails whose summary is unchanged are claimed by the new row, so
      // position sync sees the exact same host element in place and performs no DOM
      // operation at all. That is what keeps the live sandboxed document intact: moving a
      // host — even within the same document — reloads its frame, and a host is only ever
      // exchanged or reordered when its own work changed.
      // The open detail follows its configuration: it closes when the configuration leaves
      // the feed — and when its group changes, because a detail read for the old grouping
      // can no longer stand for what is on screen now.
      const present = new Set(items.map(item => str(item.config_id)));
      if (modalWork) {
        const owner = items.find(item => str(item.config_id) === str(modalWork.config_id));
        if (!owner || str(owner.group_id) !== str(modalWork.group_id)) closeModal();
      }
      for (const [id, row] of rows) {
        if (!present.has(id)) { releaseRow(row); row.node.remove(); rows.delete(id); }
      }
      items.forEach((item, index) => {
        const id = str(item.config_id), key = JSON.stringify([timezone, item]);
        let row = rows.get(id);
        if (!row || row.key !== key) {
          const reusable = new Map((row?.backings || []).map(backing => [backing.key, backing]));
          const built = rowParts(item, reusable);
          for (const orphan of reusable.values()) releaseBacking(orphan); // Reused backings leave the map as they are claimed.
          if (row) {
            // The article survives every refresh: its info swaps in place and positions sync
            // surgically, so a live iframe is never removed or moved unless its own work changed.
            row.info.replaceWith(built.info);
            row.info = built.info;
            for (const [name, value] of Object.entries(built.attrs)) row.node.setAttribute(name, value);
            syncPositions(row.thumbs, built.positions, built.source);
            rows.set(id, row = { key, node: row.node, info: built.info, thumbs: row.thumbs, backings: built.backings });
          } else {
            const thumbsContainer = el('div', { class: 'helper-gallery-thumbs' });
            const node = el('article', { ...built.attrs, tabindex: '-1' }, built.info, thumbsContainer);
            syncPositions(thumbsContainer, built.positions, built.source);
            rows.set(id, row = { key, node, info: built.info, thumbs: thumbsContainer, backings: built.backings });
          }
        }
        if (works.children[index] !== row.node) works.insertBefore(row.node, works.children[index] || null);
      });
      empty.hidden = items.length > 0;
    }
    // ---- Detail modal ---------------------------------------------------------
    async function openWork(source, id, siblings = []) {
      const configId = validId(source.config_id);
      if (destroyed || accessRevoked || !configId || !validId(id)) return;
      closeModal();
      const epoch = modalEpoch;
      modalWork = { config_id: configId, group_id: str(source.group_id), id: str(id) };
      const controller = new AbortController();
      detailRead = controller;
      const body = el('div', { class: 'modal-body helper-gallery-dialog-body' }, loading('正在读取作品…'));
      const heading = el('h3', { class: 'modal-title' }, '作品详情');
      const switcher = Array.isArray(siblings) && siblings.length > 1
        ? el('div', { class: 'helper-gallery-switcher', role: 'group', 'aria-label': '切换同模型历史作品' },
            siblings.map((entry, idx) => {
              const entryId = validId(entry?.id);
              if (!entryId) return null;
              const activeEntry = entryId === str(id);
              const label = idx === 0 ? '最新' : formatShortTime(entry.created_at);
              return el('button', {
                type: 'button',
                class: `btn btn-sm ${activeEntry ? 'btn-primary' : 'btn-secondary'}`,
                'aria-pressed': activeEntry ? 'true' : 'false',
                onclick: activeEntry ? null : () => openWork(source, entryId, siblings),
              }, label);
            }))
        : null;
      // Only the administration console passes ``onTest``: the public gallery has no write path.
      // The button tests the configuration as saved now, it does not replay this particular work.
      const test = typeof onTest === 'function' ? el('button', { type: 'button', class: 'btn btn-primary btn-sm', title: '按该配置当前保存的设置测试生成一次，不复现这件历史作品', onclick: () => onTest({ config_id: configId, work_id: str(id) }) }, '测试生成') : null;
      // Without that callback an administrator only gets a plain link to the console, where the
      // test lives. The public gallery itself never starts anything.
      const testLink = test || !settingsUrl ? null : el('a', { href: settingsUrl, class: 'btn btn-secondary btn-sm', title: '在管理台为该配置测试生成，此处不会发起请求' }, '测试生成');
      modal = el('dialog', { class: 'modal-content helper-gallery-dialog', 'aria-label': '作品详情' }, el('div', { class: 'modal-header' }, heading, el('div', { class: 'helper-gallery-dialog-actions' }, test, testLink, button('关闭', closeModal))), body);
      modal.addEventListener('cancel', closeModal); document.body.append(modal); modal.showModal();
      try {
        const work = await read(request, controller, `/gallery/configs/${configId}/works/${encodeURIComponent(id)}`);
        if (detailRead !== controller || cancelled(controller)) return;
        if (!modal || modalEpoch !== epoch) return;
        if (!work || typeof work !== 'object' || !belongsTo(work, source) || str(work.id) !== str(id)) throw new Error('作品身份响应不完整，已停止展示。');
        heading.textContent = str(work.title) || '未命名作品';
        body.replaceChildren(
          switcher,
          el('div', { class: 'helper-gallery-large' }, artwork(work, true)),
          el('div', { class: 'helper-gallery-detail-meta' },
            el('span', {}, `${modelSettings(work.model, work.reasoning_effort) || '未知模型'} · ${formatDate(work.created_at)} · ${latency(work.latency_ms)}`),
          ),
          el('h4', {}, '生成提示词'),
          el('pre', { class: 'helper-gallery-prompt' }, str(work.prompt) || '暂无提示词记录'),
        );
      } catch (failure) {
        if (detailRead !== controller || cancelled(controller)) return;
        if (!modal || modalEpoch !== epoch) return;
        failure = normalizeFailure(controller, failure);
        if ([401, 403, 409].includes(failure?.status)) { revokeAccess(failure); return; }
        if (failure?.status === 404) recheckFeed(); // A vanished work re-verifies the list once.
        body.replaceChildren(switcher, el('p', { class: 'helper-gallery-error', role: 'alert' }, safeMessage(failure, '作品读取失败。')));
      } finally {
        if (detailRead === controller) detailRead = null;
      }
    }
    function focusSource(value) {
      const id = validId(value);
      if (!id || destroyed) return false;
      const target = rows.get(id)?.node;
      if (!target) return false;
      target.scrollIntoView({ block: 'nearest' }); target.focus({ preventScroll: true }); return true;
    }
    // ---- Feed reads, validation and scheduling --------------------------------
    function validItem(item) {
      return item && typeof item === 'object' && validId(item.config_id) && validId(item.group_id);
    }
    function parseFeed(data) {
      // ``unchanged`` is honoured only against the revision this reader actually confirmed
      // with a snapshot in hand; an empty or mismatched answer never passes for success.
      if (!data || typeof data !== 'object') throw new Error('作品列表响应不完整，请稍后重试。');
      if (data.unchanged === true) {
        if (revisionOK(data.revision) && data.revision === revision && items !== null) return null;
        throw new Error('作品列表响应不完整，请稍后重试。');
      }
      if (!Array.isArray(data.items) || !revisionOK(data.revision)) throw new Error('作品列表响应不完整，请稍后重试。');
      if (data.items.some(item => !validItem(item))) throw new Error('作品列表响应不完整，请稍后重试。');
      return data;
    }
    function recheckFeed() {
      if (!revision || recheckAt === revision) return; // One re-check per confirmed revision.
      recheckAt = revision;
      refresh('recheck');
    }
    function clearTimer() { if (timer !== null) { clearTimeout(timer); timer = null; } }
    // One one-shot timer at a time: a valid future next_at, the two bounded re-checks after
    // a due time passes quietly, or a capped backoff while a visible task is active. Idle
    // galleries schedule nothing at all.
    function planSchedule() {
      clearTimer();
      syncClock();
      if (destroyed || accessRevoked || !visible() || !items) return;
      const now = Date.now();
      if (items.some(item => activeStatus(item?.status))) {
        dueRetries = 0; dueArmedFor = ''; // Active generation supersedes any quiet due-window retries.
        if (!pollSince) pollSince = now;
        if (now - pollSince < ACTIVE_CAP) {
          pollDelay = pollDelay ? Math.min(Math.round(pollDelay * 1.5), 30000) : 10000;
          timer = setTimeout(() => { timer = null; refresh('active'); }, pollDelay);
        }
        return;
      }
      pollSince = 0; pollDelay = 0;
      const due = Date.parse(nextAt || '');
      if (Number.isFinite(due) && dueArmedFor !== nextAt) {
        // First sight of this due time: one check as it passes (a small grace when it is
        // already due, because the scheduler itself ticks only every few seconds).
        const wait = due - now > 1000 ? due - now : Math.max(due - now, 0) + 250;
        timer = setTimeout(() => { timer = null; dueArmedFor = nextAt; dueRetries = DUE_RETRIES.length; refresh('due'); }, wait);
        return;
      }
      if (dueRetries > 0) {
        // The due time passed quietly — no task appeared and no new schedule either, or the
        // answer dropped next_at entirely. At most two bounded re-checks, then silence.
        const delay = DUE_RETRIES[DUE_RETRIES.length - dueRetries];
        dueRetries--;
        timer = setTimeout(() => { timer = null; refresh('due'); }, delay);
      }
    }
    function revokeAccess(failure) {
      // Lost access, a closed module or a changed binding clears everything at once:
      // rows, previews, the open detail and every pending read — the in-flight summary
      // included, so a late response can never resurrect revoked content. No automatic retry.
      accessRevoked = true;
      clearTimer();
      dueArmedFor = ''; dueRetries = 0; pollSince = 0; pollDelay = 0;
      closeModal();
      if (feedRead) { feedRead.abort(); feedRead = null; refreshPromise = null; }
      if (batchRead) batchRead.abort();
      for (const row of rows.values()) releaseRow(row);
      rows.clear();
      queue.clear();
      works.replaceChildren();
      items = null; nextAt = null; revision = null;
      toolbar.hidden = true;
      empty.hidden = true;
      initial.remove();
      updateCountdown();
      syncClock();
      showError(safeMessage(failure, '内容已移除、尚未开放或没有查看权限。'));
    }
    function feedFailed(failure) {
      if (terminal(failure)) { revokeAccess(failure); return; }
      // A transient failure never clears works already on screen or closes a valid detail.
      initial.remove();
      if (!rows.size) { toolbar.hidden = true; empty.hidden = true; updateCountdown(); }
      showError(safeMessage(failure, '作品读取失败，请稍后重试。'));
    }
    function inViewport(node) {
      if (!node?.isConnected) return false;
      const rect = node.getBoundingClientRect();
      return rect.width > 0 && rect.height > 0 && rect.bottom > 0 && rect.right > 0 &&
        rect.top < (window.innerHeight || 0) && rect.left < (window.innerWidth || 0);
    }
    function processFeed(data, manual) {
      const parsed = parseFeed(data);
      accessRevoked = false;
      error.hidden = true;
      if (parsed !== null) {
        // A newly appeared work proves the scheduler ran, so the quiet due-window retries
        // end. An answer that merely dropped next_at — or is unchanged — may still be a
        // scheduler that has not started yet, and the bounded retries continue.
        const known = new Set((items || []).flatMap(item => item.work && validId(item.work.id) ? [`${str(item.config_id)}:${validId(item.work.id)}`] : []));
        const finished = parsed.items.some(item => item.work && validId(item.work.id) && !known.has(`${str(item.config_id)}:${validId(item.work.id)}`));
        if (finished || parsed.items.some(item => activeStatus(item?.status))) { dueRetries = 0; dueArmedFor = ''; }
        revision = parsed.revision;
        nextAt = typeof parsed.next_at === 'string' ? parsed.next_at : null;
        items = parsed.items;
        draw(parsed);
      }
      // Only an explicit reload gives failed thumbnails one more chance, and only while
      // they are actually on screen; background checks must not hammer corrupt previews.
      // ``unchanged`` counts too — the failures are local, not feed state.
      if (manual) {
        for (const backing of thumbs.values()) {
          if (backing.state === 'failed' && inViewport(backing.host)) { backing.state = 'needed'; queue.add(backing); renderThumb(backing); }
        }
      }
      schedulePump();
    }
    function refresh(reason = 'manual') {
      // External callers (the reload button, the console's explicit refresh) are always
      // deliberate; only scheduled checks pass their own reason and stay revocation-bound.
      if (destroyed || !visible()) return Promise.resolve();
      if (accessRevoked && reason !== 'manual') return Promise.resolve();
      if (refreshPromise) return refreshPromise;
      const controller = new AbortController();
      feedRead = controller;
      const promise = (async () => {
        try {
          const suffix = revisionOK(revision) ? `&revision=${encodeURIComponent(revision)}` : '';
          const data = await read(request, controller, `/gallery/feed?view=summary${suffix}`);
          if (feedRead !== controller || cancelled(controller) || destroyed) return;
          processFeed(data, reason === 'manual');
        } catch (failure) {
          if (feedRead !== controller || cancelled(controller) || destroyed) return;
          feedFailed(normalizeFailure(controller, failure));
        } finally {
          // Generation-guarded: a cancelled or superseded controller neither clears the
          // state of the refresh that replaced it nor schedules checks or previews of its
          // own — only the live generation may close the books.
          if (feedRead === controller) {
            feedRead = null;
            if (refreshPromise === promise) refreshPromise = null;
            planSchedule();
            pump();
          }
        }
      })();
      refreshPromise = promise;
      return refreshPromise;
    }
    // ---- Lifecycle --------------------------------------------------------------
    // The countdown is a local display only; it runs while a valid due time is on screen
    // and stops for hidden pages, collapsed panels and revocations alike.
    function syncClock() {
      const wanted = !destroyed && visible() && Number.isFinite(Date.parse(nextAt || ''));
      if (wanted && clock === null) clock = setInterval(updateCountdown, 1000);
      else if (!wanted && clock !== null) { clearInterval(clock); clock = null; }
    }
    function pause() {
      // Hidden, collapsed or leaving: automatic reads stop and their entries reset, so a
      // late response can neither paint nor hold the view busy. The open detail is the
      // reader's own choice and finishes on its own. The cancelled refresh's bookkeeping
      // clears here: a later resume must start a fresh verification, never join this one.
      clearTimer();
      if (feedRead) { feedRead.abort(); feedRead = null; refreshPromise = null; }
      if (batchRead) batchRead.abort();
      syncClock();
    }
    function resume() {
      if (!visible() || destroyed) return;
      // Re-verification comes first: the refresh's own completion starts preview batches,
      // so nothing streams into the page before access is re-confirmed.
      syncClock();
      refresh('foreground');
    }
    function onVisibility() { if (document.hidden) pause(); else resume(); }
    function onToggle(event) {
      // Only panels that actually contain this gallery gate its reads.
      if (!(event.target instanceof HTMLDetailsElement) || !event.target.contains(root)) return;
      if (!root.closest('details:not([open])')) resume(); else pause();
    }
    function destroy() {
      if (destroyed) return;
      destroyed = true;
      closeModal();
      clearTimer();
      if (clock !== null) clearInterval(clock);
      if (feedRead) feedRead.abort();
      if (batchRead) batchRead.abort();
      viewport.disconnect();
      detachObserver.disconnect();
      thumbs.clear();
      queue.clear();
      document.removeEventListener('visibilitychange', onVisibility);
      document.removeEventListener('toggle', onToggle, true);
      window.removeEventListener('pagehide', destroy);
    }
    const viewport = new IntersectionObserver(entries => {
      for (const entry of entries) {
        const backing = thumbs.get(entry.target);
        if (!backing) { viewport.unobserve(entry.target); continue; }
        // Zero margin: offscreen works are never fetched just in case. One that leaves the
        // viewport before its batch went out drops back out of the queue instead.
        if (entry.isIntersecting) want(backing);
        else if (backing.state === 'needed' && queue.delete(backing)) backing.state = 'empty';
      }
    }, { root: null, rootMargin: '0px', threshold: 0 });
    const detachObserver = new MutationObserver(() => { if (container.isConnected) everConnected = true; else if (everConnected) destroy(); });
    detachObserver.observe(document.documentElement, { childList: true, subtree: true });
    document.addEventListener('visibilitychange', onVisibility);
    document.addEventListener('toggle', onToggle, true);
    window.addEventListener('pagehide', destroy);
    syncClock();
    const ready = refresh('initial');
    return { refresh, destroy, focusSource, ready };
  };
})();
