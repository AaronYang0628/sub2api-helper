/* Announcement polls for Wei-Shaw/sub2api: vote cards inside the official announcement
 * popup and bell detail, an insert/edit helper for the announcement form, the portal
 * list and the console management list.
 *
 * Vanilla DOM only: every label from the network goes in through textContent, no HTML is
 * ever parsed, and nothing here reads or stores a token. The native entry hands in the
 * shared request/token functions on every scan; this component compares identities before
 * acting on a late answer and never writes credentials into the DOM.
 *
 * Link shape (one per line of the announcement markdown, exact):
 *   [参与投票](/custom/sub2api-helper-polls?poll=<32 lowercase hex>)
 * The plain link stays usable wherever this script does not run; the card replaces it
 * visually only after the question itself was read successfully.
 */
'use strict';
(() => {
  if (window.helperPolls) return;
  const LINK_PATH = '/custom/sub2api-helper-polls?poll=';
  const LINK_EXACT = /^\/custom\/sub2api-helper-polls\?poll=([0-9a-f]{32})$/;
  const POLL_ID = /^[0-9a-f]{32}$/;
  // The line as inserted into the markdown source: same text, same target, alone on its line.
  // The anchor in the pattern keeps inline mentions inside a sentence from ever being
  // listed or removed — the backend binds only a marker that has its line to itself.
  const MARKDOWN_LINE = /(^|\n)[ \t]*\[参与投票\]\(\/custom\/sub2api-helper-polls\?poll=([0-9a-f]{32})\)[ \t]*(?=\n|$)/g;
  const PREVIEW_PATH = 'M6 18L18 6M6 6l12 12';
  const REAL_PATH = 'M5 13l4 4L19 7';
  const MAX_OPTIONS = 10, MIN_OPTIONS = 2;
  let sequence = 0;

  function el(tag, properties = {}, ...children) {
    const result = document.createElement(tag);
    for (const [key, value] of Object.entries(properties)) {
      if (value === undefined || value === null || value === false) continue;
      if (key === 'class') result.className = value;
      else if (key.startsWith('on')) result.addEventListener(key.slice(2), value);
      else if (['value', 'disabled', 'checked', 'hidden', 'readOnly', 'required', 'open'].includes(key)) result[key] = value;
      else result.setAttribute(key, value === true ? '' : String(value));
    }
    for (const child of children.flat(Infinity)) {
      if (child !== null && child !== undefined && child !== false) result.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return result;
  }
  function text(message) { return document.createTextNode(message); }
  function spinner() { return el('span', { class: 'helper-poll-spinner', 'aria-hidden': 'true' }); }
  function loadingNote(message) { return el('p', { class: 'helper-poll-note', role: 'status' }, spinner(), message); }
  function errorNote(message) { return el('p', { class: 'helper-poll-note helper-poll-error', role: 'alert' }, message); }
  function failureMessage(error) { return error?.message || '操作未完成，请稍后重试。'; }
  function deadlinePassed(view) { return Boolean(view?.closes_at) && Number.isFinite(Date.parse(view.closes_at)) && Date.parse(view.closes_at) <= Date.now(); }
  function ended(view) { return Boolean(view?.closed) || deadlinePassed(view); }
  function formatTime(iso) {
    const time = new Date(iso);
    if (!Number.isFinite(time.getTime())) return '';
    return time.toLocaleString('zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false });
  }
  function toLocalInput(iso) {
    const time = new Date(iso);
    if (!Number.isFinite(time.getTime())) return '';
    const pad = value => String(value).padStart(2, '0');
    return `${time.getFullYear()}-${pad(time.getMonth() + 1)}-${pad(time.getDate())}T${pad(time.getHours())}:${pad(time.getMinutes())}`;
  }
  function validOptions(view) { return Array.isArray(view?.options) && view.options.length >= MIN_OPTIONS && view.options.every(option => typeof option === 'string'); }
  function resultsOf(view) {
    const results = view?.results;
    if (!results || !Array.isArray(results.counts) || !validOptions(view)) return null;
    if (results.counts.length !== view.options.length || results.counts.some(count => !Number.isFinite(count) || count < 0)) return null;
    return { voters: Number.isFinite(results.voters) ? results.voters : 0, counts: results.counts };
  }
  function votedChoices(view) {
    if (!Array.isArray(view?.choices) || !validOptions(view)) return new Set();
    return new Set(view.choices.filter(choice => Number.isInteger(choice) && choice >= 0 && choice < view.options.length));
  }
  function stateLabel(view) {
    if (view.closed) return '已关闭';
    if (deadlinePassed(view)) return '已截止';
    return '进行中';
  }
  function badge(label, kind = '') { return el('span', { class: `helper-poll-badge ${kind}`.trim() }, label); }

  /* ===== The voter-facing card. ctl carries votable plus onVote(choices, revision) and an
   * optional refresh() that repaints the card from a fresh read after a failed submit. */
  function paintCard(card, view, ctl = {}) {
    card.replaceChildren();
    card.classList.add('helper-poll');
    const mine = votedChoices(view);
    const voted = mine.size > 0;
    const over = ended(view);
    const results = resultsOf(view);
    const showResults = Boolean(results) && (voted || over);
    const interactive = ctl.votable === true && !over && !voted && validOptions(view);

    card.append(el('div', { class: 'helper-poll-head' },
      el('div', { class: 'helper-poll-question' }, String(view.question ?? '')),
      el('div', { class: 'helper-poll-badges' },
        badge(view.multiple ? '多选' : '单选'),
        badge(stateLabel(view), over ? 'closed' : 'open'),
        showResults ? badge(`${results.voters} 人参与`, 'voters') : null)));

    const list = el('div', { class: 'helper-poll-options' });
    // One radio group per rendered card, never per poll: the same question can sit in the
    // popup and the bell detail at once, and shared names would deselect across the two.
    const group = `helper-poll-choice-${++sequence}`;
    if (interactive) {
      view.options.forEach((option, index) => {
        const control = el('input', { type: view.multiple ? 'checkbox' : 'radio', name: group, value: String(index), class: 'helper-poll-choice' });
        list.append(el('label', { class: 'helper-poll-option helper-poll-pick' }, control, el('span', { class: 'helper-poll-option-text' }, option)));
      });
    } else {
      const total = showResults ? results.counts.reduce((sum, count) => sum + count, 0) : 0;
      view.options.forEach((option, index) => {
        const row = el('div', { class: `helper-poll-option${mine.has(index) ? ' mine' : ''}` },
          el('span', { class: 'helper-poll-option-text' }, mine.has(index) ? [el('span', { class: 'helper-poll-check', 'aria-label': '我的选择' }, '✓'), option] : option));
        if (showResults) {
          const count = results.counts[index], percent = total > 0 ? Math.round((count / total) * 100) : 0;
          const bar = el('span', { class: 'helper-poll-bar-fill' });
          bar.style.width = `${percent}%`;
          row.append(el('span', { class: 'helper-poll-count' }, `${count} 票 · ${percent}%`), el('span', { class: 'helper-poll-bar', 'aria-hidden': 'true' }, bar));
        }
        list.append(row);
      });
    }
    card.append(list);

    const meta = [];
    if (view.closes_at && formatTime(view.closes_at)) meta.push(`${over && !view.closed ? '已于' : '截止'} ${formatTime(view.closes_at)}`);
    else meta.push('无截止时间');
    card.append(el('p', { class: 'helper-poll-meta' }, meta.join(' · ')));

    if (interactive) {
      const message = el('p', { class: 'helper-poll-note helper-poll-error', role: 'alert', hidden: true });
      const submit = el('button', { type: 'button', class: 'btn btn-primary helper-poll-submit' }, '提交投票');
      let busy = false;
      submit.addEventListener('click', async () => {
        if (busy) return;
        // The deadline can pass while the card sits open; re-read the clock at click time.
        if (deadlinePassed(view)) {
          if (!card.isConnected) return;
          paintCard(card, view, ctl);
          return;
        }
        const choices = [...list.querySelectorAll('input:checked')].map(control => Number(control.value)).filter(Number.isInteger);
        if (!choices.length) { message.textContent = '请先选择至少一个选项。'; message.hidden = false; return; }
        if (!view.multiple && choices.length !== 1) { message.textContent = '此投票只能选择一个选项。'; message.hidden = false; return; }
        busy = true; message.hidden = true; submit.disabled = true; submit.textContent = '正在提交…';
        try {
          const updated = await ctl.onVote(choices, view.revision);
          if (!card.isConnected) return;
          if (updated && typeof updated === 'object') paintCard(card, updated, ctl);
        } catch (error) {
          if (!card.isConnected) return;
          message.textContent = failureMessage(error);
          message.hidden = false;
          submit.disabled = false; submit.textContent = '提交投票';
          busy = false;
          ctl.refresh?.();
          return;
        }
        busy = false;
      });
      card.append(el('div', { class: 'helper-poll-actions' }, submit), message);
    } else if (voted && !over) {
      card.append(el('p', { class: 'helper-poll-note' }, '你已参与投票，结果实时统计。'));
    } else if (over && !voted) {
      card.append(el('p', { class: 'helper-poll-note' }, view.closed ? '投票已由管理员关闭。' : '投票已截止。'));
    }
    if (ctl.caption) card.append(el('p', { class: 'helper-poll-caption' }, ctl.caption));
  }

  /* ===== Shared administrator pieces: state, counts and the two destructive actions. */
  function adminSummaryRows(view) {
    const results = resultsOf(view) || { voters: 0, counts: view.options.map(() => 0) };
    const total = results.counts.reduce((sum, count) => sum + count, 0);
    return el('div', { class: 'helper-poll-options' }, view.options.map((option, index) => {
      const count = results.counts[index], percent = total > 0 ? Math.round((count / total) * 100) : 0;
      const bar = el('span', { class: 'helper-poll-bar-fill' });
      bar.style.width = `${percent}%`;
      return el('div', { class: 'helper-poll-option' },
        el('span', { class: 'helper-poll-option-text' }, option),
        el('span', { class: 'helper-poll-count' }, `${count} 票 · ${percent}%`),
        el('span', { class: 'helper-poll-bar', 'aria-hidden': 'true' }, bar));
    }));
  }
  function adminMeta(view) {
    const parts = [];
    if (view.announcement_id == null) parts.push('草稿（尚未关联已发布公告）');
    parts.push(view.multiple ? '多选' : '单选', stateLabel(view));
    const results = resultsOf(view);
    parts.push(`${results ? results.voters : 0} 人参与`);
    if (view.closes_at && formatTime(view.closes_at)) parts.push(`截止 ${formatTime(view.closes_at)}`); else parts.push('无截止时间');
    return el('p', { class: 'helper-poll-meta' }, parts.join(' · '));
  }
  /* A two-step action: the first click arms the button, the second within four seconds runs it. */
  function armedButton(label, armedLabel, action, classes = 'helper-poll-mini') {
    const control = el('button', { type: 'button', class: classes }, label);
    let timer = 0, busy = false;
    control.addEventListener('click', async () => {
      if (busy) return;
      if (!control.dataset.armed) {
        control.dataset.armed = '1'; control.textContent = armedLabel;
        timer = setTimeout(() => { control.dataset.armed = ''; delete control.dataset.armed; control.textContent = label; }, 4000);
        return;
      }
      clearTimeout(timer);
      delete control.dataset.armed;
      busy = true; control.disabled = true; control.textContent = label;
      try { await action(control); } finally { busy = false; control.disabled = false; control.textContent = label; }
    });
    return control;
  }

  /* ===== Portal list: every poll the visitor may see, voted through their own session. */
  async function portal(container, request, focusId) {
    const list = (focus, after) => {
      const params = new URLSearchParams();
      if (POLL_ID.test(focus)) params.set('focus', focus);
      if (POLL_ID.test(after)) params.set('after', after);
      return request('/polls' + (params.size ? `?${params}` : ''));
    };
    const paint = async (after = '') => {
      const loading = loadingNote('正在加载公告投票…');
      if (after) container.append(loading); else container.replaceChildren(loading);
      let items, next;
      try {
        const data = await list(focusId, after);
        if (!loading.isConnected) return;
        next = data?.after;
        items = Array.isArray(data?.items) ? data.items.filter(validOptions) : [];
      } catch (error) {
        if (!container.isConnected) return;
        const retry = el('button', { type: 'button', class: 'btn btn-secondary helper-poll-submit', onclick: () => { void paint(); } }, '重试');
        container.replaceChildren(el('div', { class: 'helper-poll' }, errorNote(failureMessage(error)), el('div', { class: 'helper-poll-actions' }, retry)));
        return;
      }
      loading.remove();
      if (!items.length && !next && !container.childElementCount) {
        container.append(el('div', { class: 'helper-poll' },
          el('p', { class: 'helper-poll-note' }, focusId && POLL_ID.test(focusId) ? '链接指向的投票当前不可见或已结束。' : '目前没有可见的投票。')));
        return;
      }
      let focused = null;
      for (const view of items) {
        const card = el('div', { class: 'helper-poll-frame' });
        const ctl = {
          votable: true,
          onVote: async (choices, revision) => request(`/polls/${view.id}/vote`, 'POST', { choices, revision }),
          refresh: async () => {
            try {
              const data = await list(view.id);
              if (!card.isConnected) return;
              const fresh = (Array.isArray(data?.items) ? data.items : []).find(item => item.id === view.id);
              if (fresh && validOptions(fresh)) paintCard(card, fresh, ctl);
              else if (!fresh) card.replaceChildren(el('p', { class: 'helper-poll-note' }, '此投票当前不可见或已结束。'));
            } catch (_) { /* The original error stays visible; the next action retries. */ }
          },
        };
        paintCard(card, view, ctl);
        if (focusId && view.id === focusId) focused = card;
        container.append(card);
      }
      if (focused) {
        focused.classList.add('helper-poll-focused');
        focused.scrollIntoView({ block: 'start' });
      } else if (focusId && !after) {
        container.prepend(errorNote('链接指向的投票当前不可见。'));
      }
      if (POLL_ID.test(next) && next !== after) {
        const more = el('button', { type: 'button', class: 'btn btn-secondary helper-poll-submit',
          onclick: () => { more.remove(); void paint(next); } }, '加载更多投票');
        container.append(more);
      }
    };
    await paint();
  }

  /* ===== Console management list: totals, early close and draft cleanup. */
  function manage(container, api) {
    const state = { items: new Map(), generation: 0 };
    const rowError = el('p', { class: 'helper-poll-note helper-poll-error', role: 'alert', hidden: true });
    function showError(message) { rowError.textContent = message; rowError.hidden = !message; }
    function pollCard(view) {
      const actions = el('div', { class: 'helper-poll-actions' });
      if (!view.closed) {
        actions.append(armedButton('提前关闭', '确认关闭？', async control => {
          control.textContent = '正在关闭…';
          try {
            const updated = await api(`/polls/${view.id}/close`, 'POST', { revision: view.revision });
            if (updated && typeof updated === 'object') { state.items.set(view.id, updated); repaint(); }
            showError('');
          } catch (error) { showError(failureMessage(error)); }
        }));
      }
      if (view.announcement_id == null) {
        actions.append(armedButton('清理草稿', '确认删除？', async control => {
          control.textContent = '正在删除…';
          try {
            await api(`/polls/${view.id}`, 'DELETE', { revision: view.revision });
            state.items.delete(view.id);
            repaint();
            showError('');
          } catch (error) { showError(failureMessage(error)); }
        }, 'helper-poll-mini danger'));
      }
      return el('div', { class: 'helper-poll helper-poll-manage-item', 'data-poll-id': view.id },
        el('div', { class: 'helper-poll-head' },
          el('div', { class: 'helper-poll-question' }, String(view.question ?? '')),
          el('div', { class: 'helper-poll-badges' }, badge(view.multiple ? '多选' : '单选'), badge(stateLabel(view), ended(view) ? 'closed' : 'open'), view.announcement_id == null ? badge('草稿', 'draft') : null)),
        adminMeta(view), adminSummaryRows(view), actions);
    }
    function repaint() {
      const list = [...state.items.values()];
      container.replaceChildren(rowError);
      if (!list.length) { container.append(el('p', { class: 'helper-poll-note' }, '还没有投票。在原站公告编辑框中使用「插入投票」创建。')); return; }
      for (const view of list) container.append(pollCard(view));
    }
    async function load() {
      const generation = ++state.generation;
      container.replaceChildren(loadingNote('正在读取投票…'));
      try {
        const data = await api('/polls');
        if (generation !== state.generation || !container.isConnected) return;
        state.items = new Map((Array.isArray(data?.items) ? data.items : []).filter(validOptions).map(view => [view.id, view]));
        showError('');
        repaint();
      } catch (error) {
        if (generation !== state.generation || !container.isConnected) return;
        const retry = el('button', { type: 'button', class: 'btn btn-secondary helper-poll-submit', onclick: () => { void load(); } }, '重试');
        container.replaceChildren(errorNote(failureMessage(error)), el('div', { class: 'helper-poll-actions' }, retry));
      }
    }
    void load();
    return { reload: load };
  }

  /* ===== Native bridge: announcement popup / bell detail voting and the form helper. */
  const bridge = { token: undefined, instances: new Map(), forms: new WeakSet(), dialogs: new Set() };

  function overlayKind(anchor) {
    const markdown = anchor.closest('.markdown-body');
    if (!markdown) return null;
    const overlay = anchor.closest('div.fixed, div[class*="inset-0"]');
    if (!overlay || overlay.parentElement !== document.body || typeof overlay.className !== 'string') return null;
    const cls = overlay.className;
    // AnnouncementPopup.vue: z-[120], a 680px panel, the markdown in the 50vh scroll body and
    // the one dismiss button in the footer. Preview is told from the real popup by the
    // dismiss icon alone — X when previewing, the check mark for a live announcement —
    // because neither the button text nor the route can be trusted across languages.
    if (/(^|\s)z-\[120\](\s|$)/.test(cls)) {
      if (!overlay.querySelector(':scope > div.max-w-\\[680px\\]')) return null;
      if (!markdown.closest('.max-h-\\[50vh\\]')) return null;
      const dismiss = overlay.querySelector('[data-testid="announcement-popup-dismiss"]');
      if (!dismiss) return null;
      const path = dismiss.querySelector('svg path')?.getAttribute('d') || '';
      if (path === REAL_PATH) return 'vote';
      if (path === PREVIEW_PATH) return 'preview';
      return null;
    }
    // AnnouncementBell.vue detail modal: z-[110], a 780px panel, the markdown in the 60vh
    // scroll body and a footer row holding the plain close button. Anything else with the
    // same z-index is not ours to touch.
    if (/(^|\s)z-\[110\](\s|$)/.test(cls)) {
      const panel = overlay.querySelector(':scope > div.max-w-\\[780px\\]');
      if (!panel) return null;
      if (!markdown.closest('.max-h-\\[60vh\\]')) return null;
      const sections = panel.querySelectorAll(':scope > div');
      if (sections.length < 3) return null;
      if (!sections[sections.length - 1].querySelector('button')) return null;
      return 'vote';
    }
    return null;
  }
  /* The exact link on its own markdown line. Marked keeps single newlines as <br> inside
   * one paragraph, so the line is everything between the surrounding breaks: it may hold
   * only the anchor and whitespace, while text on the lines before or after is fine —
   * that is exactly what the source rule (one line, nothing but the marker) renders to. */
  function standaloneDetail(anchor) {
    const paragraph = anchor.parentElement;
    if (!paragraph || paragraph.tagName !== 'P') return null;
    let prevBreak = null, nextBreak = null;
    for (let node = anchor.previousSibling; node; node = node.previousSibling) {
      if (node.nodeType === Node.ELEMENT_NODE && node.tagName === 'BR') { prevBreak = node; break; }
      if (node.nodeType === Node.TEXT_NODE && node.textContent.trim() === '') continue;
      return null;
    }
    for (let node = anchor.nextSibling; node; node = node.nextSibling) {
      if (node.nodeType === Node.ELEMENT_NODE && node.tagName === 'BR') { nextBreak = node; break; }
      if (node.nodeType === Node.TEXT_NODE && node.textContent.trim() === '') continue;
      return null;
    }
    const contentOutside = node => {
      if (node.nodeType === Node.TEXT_NODE) return node.textContent.trim() !== '';
      if (node.nodeType === Node.ELEMENT_NODE) return node.tagName !== 'BR';
      return false;
    };
    let beforeContent = false, afterContent = false;
    for (let node = (prevBreak || anchor).previousSibling; node; node = node.previousSibling) if (contentOutside(node)) { beforeContent = true; break; }
    for (let node = (nextBreak || anchor).nextSibling; node; node = node.nextSibling) if (contentOutside(node)) { afterContent = true; break; }
    return { paragraph, prevBreak, nextBreak, beforeContent, afterContent, solo: !beforeContent && !afterContent };
  }
  function pollIdOf(anchor) {
    if ((anchor.textContent || '').trim() !== '参与投票') return null;
    const match = LINK_EXACT.exec(anchor.getAttribute('href') || '');
    return match ? match[1] : null;
  }
  function teardown(instance) {
    instance.controller.abort();
    for (const node of instance.hidden) node.classList.remove('helper-poll-gone');
    instance.hidden = [];
    instance.container?.remove();
    if (bridge.instances.get(instance.anchor) === instance) bridge.instances.delete(instance.anchor);
  }
  function hideLink(instance) {
    // Hide what the link's own line occupied, no more: a solo paragraph folds away whole,
    // a shared one loses the anchor plus the break that separated it from the other text.
    const detail = instance.detail;
    if (!detail) return;
    const hide = node => { node.classList.add('helper-poll-gone'); instance.hidden.push(node); };
    if (detail.solo) { hide(detail.paragraph); return; }
    hide(instance.anchor);
    // The break on the side that has text separated the link's line from it; removing the
    // line must not leave that blank space, nor ever merge two real lines into one.
    if (detail.beforeContent && detail.prevBreak) hide(detail.prevBreak);
    if (detail.afterContent && detail.nextBreak) hide(detail.nextBreak);
  }
  // Several markers in one preview share the one in-flight admin list request.
  // Never reuse a result across popups, logins, or subsequent previews.
  const previews = new WeakMap();
  async function readInstance(instance, request) {
    if (instance.mode === 'preview') {
      const overlay = instance.anchor.closest('.markdown-body');
      let pending = previews.get(overlay);
      if (!pending || pending.identity !== instance.identity) {
        pending = { identity: instance.identity, result: request('/native/admin/polls') };
        previews.set(overlay, pending);
      }
      let data;
      try { data = await pending.result; }
      finally { if (previews.get(overlay) === pending) previews.delete(overlay); }
      const items = Array.isArray(data?.items) ? data.items : [];
      const view = items.find(item => item.id === instance.id);
      if (!view || !validOptions(view)) throw new Error('预览中未找到对应投票，可能尚未保存或已被清理。');
      return { ...view, choices: [], results: null };
    }
    const view = await request(`/native/polls/${instance.id}`, 'GET', undefined, instance.controller.signal);
    if (!view || view.id !== instance.id || !validOptions(view)) throw new Error('投票数据不完整，请稍后重试。');
    return view;
  }
  async function loadInstance(instance, request) {
    const container = instance.container;
    container.replaceChildren(loadingNote('正在读取投票…'));
    try {
      const view = await readInstance(instance, request);
      if (!container.isConnected || bridge.instances.get(instance.anchor) !== instance) return;
      hideLink(instance);
      const ctl = instance.mode === 'preview'
        ? { votable: false, caption: '公告预览：这里只确认投票位置，不读取结果，也不能投票。' }
        : {
          votable: true,
          onVote: async (choices, revision) => {
            if (instance.token() !== instance.identity) throw new Error('登录状态已变化，请重新打开公告。');
            const answer = await request(`/native/polls/${instance.id}/vote`, 'POST', { choices, revision });
            // The vote may land while the reader switches accounts or the popup closes: only
            // the still-live instance may repaint itself with the answer.
            if (instance.token() !== instance.identity || bridge.instances.get(instance.anchor) !== instance) return null;
            return answer;
          },
          refresh: () => {
            readInstance(instance, request).then(fresh => {
              if (!container.isConnected || bridge.instances.get(instance.anchor) !== instance) return;
              const card = container.querySelector('.helper-poll');
              if (card && fresh) paintCard(card, fresh, ctl);
            }).catch(() => {});
          },
        };
      const card = el('div', { class: 'helper-poll-frame' });
      paintCard(card, view, ctl);
      container.replaceChildren(card);
    } catch (error) {
      if (!container.isConnected || bridge.instances.get(instance.anchor) !== instance) return;
      instance.failed = true;
      const retry = el('button', { type: 'button', class: 'helper-poll-mini' }, '重试');
      retry.addEventListener('click', () => {
        if (bridge.instances.get(instance.anchor) !== instance) return;
        instance.failed = false;
        void loadInstance(instance, request);
      });
      // The original link is never hidden on a failure: it stays the working fallback.
      container.replaceChildren(el('div', { class: 'helper-poll-fallback' }, errorNote(failureMessage(error)), retry));
    }
  }

  /* ----- The announcement form helper: list the linked polls, create, edit, close, clean. */
  function pollIdsIn(text) {
    const ids = [];
    for (const match of text.matchAll(MARKDOWN_LINE)) if (!ids.includes(match[2])) ids.push(match[2]);
    return ids;
  }
  function insertLink(textarea, id) {
    const line = `[参与投票](${LINK_PATH}${id})`;
    const value = textarea.value;
    const cursor = typeof textarea.selectionEnd === 'number' ? textarea.selectionEnd : value.length;
    const before = value.slice(0, cursor);
    const after = value.slice(cursor);
    // The link goes after the end of the cursor's line, as its own paragraph: a blank line
    // on each side is what keeps marked from folding it into the text before or after it.
    const lineEnd = after.indexOf('\n');
    const consumed = lineEnd === -1 ? after.length : lineEnd + 1;
    const head = before + after.slice(0, consumed);
    const rest = after.slice(consumed);
    let prefix;
    if (!head || head.endsWith('\n\n')) prefix = '';
    else if (head.endsWith('\n')) prefix = '\n';
    else prefix = '\n\n';
    let suffix;
    if (!rest) suffix = '\n';
    else if (rest.startsWith('\n')) suffix = '\n';
    else suffix = '\n\n';
    textarea.value = head + prefix + line + suffix + rest;
    const caret = (head + prefix + line).length;
    try { textarea.setSelectionRange(caret, caret); } catch (_) { /* readonly or detached */ }
    textarea.dispatchEvent(new Event('input', { bubbles: true }));
  }
  function removeLink(textarea, id) {
    const value = textarea.value;
    // Only the marker that owns its line is removed: an identical link inside a sentence
    // is the writer's own text and must survive a draft cleanup untouched.
    const pattern = new RegExp(`(^|\\n)[ \\t]*\\[参与投票\\]\\(\\/custom\\/sub2api-helper-polls\\?poll=${id}\\)[ \\t]*(?=\\n|$)`);
    const match = pattern.exec(value);
    if (!match) return;
    // Take the exact line out together with one separating blank line, keeping the rest as typed.
    let start = match.index + match[1].length, end = match.index + match[0].length;
    if (value.slice(end, end + 2) === '\n\n') end += 2;
    else if (value.slice(end, end + 1) === '\n') end += 1;
    else if (value.slice(Math.max(0, start - 2), start) === '\n\n') start -= 2;
    else if (value.slice(Math.max(0, start - 1), start) === '\n') start -= 1;
    textarea.value = value.slice(0, start) + value.slice(end);
    textarea.dispatchEvent(new Event('input', { bubbles: true }));
  }
  function openFormDialog(textarea, request, token) {
    const identity = token();
    const items = new Map();
    let editing = null; // null | {mode:'create'} | {mode:'edit', id}
    let busy = false;

    const dialog = el('dialog', { class: 'modal-content helper-poll-dialog', 'aria-label': '公告投票' });
    const body = el('div', { class: 'modal-body helper-poll-body' });
    const record = { form: textarea.form, identity, close: null };
    const close = () => {
      if (dialog.open) dialog.close();
      dialog.remove();
      bridge.dialogs.delete(record);
    };
    record.close = close;
    const live = () => dialog.isConnected && textarea.isConnected && token() === identity;
    dialog.addEventListener('cancel', () => { dialog.remove(); bridge.dialogs.delete(record); });
    const head = el('div', { class: 'modal-header' },
      el('h3', { class: 'modal-title' }, '公告投票'),
      el('button', { type: 'button', class: 'helper-poll-mini', 'aria-label': '关闭', onclick: close }, '✕'));
    const footer = el('div', { class: 'modal-footer helper-poll-footer' },
      el('span', { class: 'helper-poll-meta' }, '请先在 Helper「功能与菜单」启用公告投票。投票只对能看到已发布公告的用户开放。'),
      el('button', { type: 'button', class: 'btn btn-secondary', onclick: close }, '完成'));
    dialog.append(head, body, footer);

    const listBox = el('div', { class: 'helper-poll-form-list' });
    const editorBox = el('div', { class: 'helper-poll-editor-box' });
    const createButton = el('button', { type: 'button', class: 'btn btn-secondary helper-poll-submit', onclick: () => { if (!busy) startEdit({ mode: 'create' }); } }, '新建投票');

    function editorFields(prefill) {
      const question = el('input', { class: 'input', type: 'text', maxlength: '200', 'aria-label': '投票问题', value: prefill?.question || '' });
      const optionInputs = [];
      const optionsBox = el('div', { class: 'helper-poll-editor-options' });
      const addOption = el('button', { type: 'button', class: 'helper-poll-mini' }, '＋ 添加选项');
      function optionRow(value = '') {
        const input = el('input', { class: 'input', type: 'text', maxlength: '100', 'aria-label': '选项内容', value });
        const remove = el('button', { type: 'button', class: 'helper-poll-mini', 'aria-label': '移除此选项', onclick: () => {
          if (optionInputs.length <= MIN_OPTIONS) return;
          optionInputs.splice(optionInputs.indexOf(row), 1);
          row.remove();
          addOption.disabled = optionInputs.length >= MAX_OPTIONS;
        } }, '✕');
        const row = el('div', { class: 'helper-poll-editor-option' }, input, remove);
        row.input = input;
        optionInputs.push(row);
        optionsBox.append(row);
        addOption.disabled = optionInputs.length >= MAX_OPTIONS;
        return row;
      }
      addOption.addEventListener('click', () => { if (optionInputs.length < MAX_OPTIONS) optionRow(''); });
      for (const value of prefill?.options || ['', '']) optionRow(value);
      const multiple = el('input', { type: 'checkbox', class: 'helper-poll-choice', checked: Boolean(prefill?.multiple) });
      const closes = el('input', { class: 'input', type: 'datetime-local', max: '9999-12-31T23:59', value: prefill?.closes_at ? toLocalInput(prefill.closes_at) : '' });
      return { question, optionInputs, optionsBox, multiple, closes, addOption };
    }
    function readEditor(fields) {
      const question = fields.question.value.trim();
      const options = fields.optionInputs.map(row => row.input.value.trim()).filter(Boolean);
      if (!question) return { error: '请填写投票问题。' };
      if (options.length < MIN_OPTIONS) return { error: `至少需要 ${MIN_OPTIONS} 个非空选项。` };
      if (new Set(options).size !== options.length) return { error: '选项内容不能重复。' };
      let closes_at = null;
      if (fields.closes.value) {
        const time = new Date(fields.closes.value);
        if (!Number.isFinite(time.getTime())) return { error: '截止时间格式无效。' };
        closes_at = time.toISOString();
      }
      return { value: { question, options, multiple: Boolean(fields.multiple.checked), closes_at } };
    }
    function startEdit(state, prefill) {
      editing = state;
      const fields = editorFields(prefill);
      const { question, optionsBox, addOption, multiple, closes } = fields;
      const errorLine = el('p', { class: 'helper-poll-note helper-poll-error', role: 'alert', hidden: true });
      const save = el('button', { type: 'button', class: 'btn btn-primary helper-poll-submit' }, state.mode === 'edit' ? '保存修改' : '保存并插入公告');
      const cancel = el('button', { type: 'button', class: 'btn btn-secondary helper-poll-submit', onclick: () => { editing = null; paintEditor(); } }, '取消编辑');
      save.addEventListener('click', async () => {
        if (busy) return;
        const outcome = readEditor(fields);
        if (outcome.error) { errorLine.textContent = outcome.error; errorLine.hidden = false; return; }
        errorLine.hidden = true;
        busy = true; save.disabled = true; save.textContent = '正在保存…';
        try {
          if (!live()) throw new Error('登录状态已变化，请重新打开。');
          let saved;
          if (state.mode === 'edit') {
            const current = items.get(state.id);
            if (!current) throw new Error('投票已被移除，请刷新列表。');
            saved = await request(`/native/admin/polls/${state.id}`, 'PUT', { ...outcome.value, revision: current.revision });
          } else {
            saved = await request('/native/admin/polls', 'POST', outcome.value);
          }
          if (!live()) return;
          if (!POLL_ID.test(saved?.id) || !validOptions(saved)) throw new Error('投票保存结果不完整，请刷新核对。');
          items.set(saved.id, saved);
          if (state.mode === 'create') insertLink(textarea, saved.id);
          editing = null;
          paintList();
          paintEditor();
        } catch (error) {
          errorLine.textContent = failureMessage(error);
          errorLine.hidden = false;
        } finally {
          busy = false; save.disabled = false; save.textContent = state.mode === 'edit' ? '保存修改' : '保存并插入公告';
        }
      });
      editorBox.replaceChildren(el('div', { class: 'helper-poll-editor' },
        el('div', { class: 'helper-poll-field' }, el('span', { class: 'input-label' }, state.mode === 'edit' ? '编辑投票问题' : '投票问题'), question),
        el('div', { class: 'helper-poll-field' }, el('span', { class: 'input-label' }, `选项（${MIN_OPTIONS}–${MAX_OPTIONS} 个，内容不能重复）`), optionsBox, el('div', {}, addOption)),
        el('label', { class: 'helper-poll-checkline' }, multiple, '允许多选'),
        el('div', { class: 'helper-poll-field' }, el('span', { class: 'input-label' }, '截止时间（可选）'), closes, el('small', { class: 'input-hint' }, '留空则不自动截止；到点后不能再投票。')),
        errorLine,
        el('div', { class: 'helper-poll-actions' }, save, cancel)));
    }
    function paintEditor() {
      if (!editing) { editorBox.replaceChildren(); return; }
      const state = editing;
      if (state.mode === 'edit') {
        const view = items.get(state.id);
        if (!view) { editing = null; editorBox.replaceChildren(); return; }
        startEdit(state, view);
      } else startEdit(state);
    }
    const rowErrors = new Map(); // poll id → the last refused action's message, shown inside its row
    function adminRow(view) {
      const actions = el('div', { class: 'helper-poll-actions' });
      const results = resultsOf(view);
      const frozen = (results?.voters || 0) > 0;
      if (!view.closed && !frozen) {
        actions.append(el('button', { type: 'button', class: 'helper-poll-mini', onclick: () => { if (!busy) { editing = { mode: 'edit', id: view.id }; paintEditor(); } } }, '编辑'));
      }
      if (!view.closed) {
        actions.append(armedButton('提前关闭', '确认关闭？', async control => {
          control.textContent = '正在关闭…';
          try {
            if (!live()) throw new Error('登录状态已变化，请重新打开。');
            const updated = await request(`/native/admin/polls/${view.id}/close`, 'POST', { revision: view.revision });
            // The form can be closed mid-flight: a late answer must not rewrite a dialog
            // that no longer belongs to the announcement in front of the administrator.
            if (!live()) return;
            if (updated && typeof updated === 'object') items.set(view.id, updated);
            rowErrors.delete(view.id);
          } catch (error) {
            if (!live()) return;
            rowErrors.set(view.id, failureMessage(error));
          }
          paintList();
        }));
      }
      if (view.announcement_id == null) {
        actions.append(armedButton('清理草稿', '确认删除？', async control => {
          control.textContent = '正在删除…';
          try {
            if (!live()) throw new Error('登录状态已变化，请重新打开。');
            await request(`/native/admin/polls/${view.id}`, 'DELETE', { revision: view.revision });
            if (!live()) return;
            items.delete(view.id);
            rowErrors.delete(view.id);
            removeLink(textarea, view.id);
            if (editing?.mode === 'edit' && editing.id === view.id) { editing = null; paintEditor(); }
          } catch (error) {
            if (!live()) return;
            rowErrors.set(view.id, failureMessage(error));
          }
          paintList();
        }, 'helper-poll-mini danger'));
      }
      return el('div', { class: 'helper-poll helper-poll-manage-item', 'data-poll-id': view.id },
        el('div', { class: 'helper-poll-head' },
          el('div', { class: 'helper-poll-question' }, String(view.question ?? '')),
          el('div', { class: 'helper-poll-badges' }, badge(view.multiple ? '多选' : '单选'), badge(stateLabel(view), ended(view) ? 'closed' : 'open'), view.announcement_id == null ? badge('草稿', 'draft') : null)),
        adminMeta(view), adminSummaryRows(view), actions,
        rowErrors.get(view.id) ? el('p', { class: 'helper-poll-note helper-poll-error', role: 'alert' }, rowErrors.get(view.id)) : null);
    }
    function paintList() {
      const ids = pollIdsIn(textarea.value);
      const rows = [];
      for (const id of ids) {
        const view = items.get(id);
        if (view) rows.push(adminRow(view));
        else rows.push(el('div', { class: 'helper-poll helper-poll-manage-item', 'data-poll-id': id },
          el('p', { class: 'helper-poll-note' }, `投票 ${id.slice(0, 8)}… 未在助手记录中找到，可能已被清理。请从公告正文中移除对应链接。`)));
      }
      listBox.replaceChildren();
      if (!rows.length) listBox.append(el('p', { class: 'helper-poll-note' }, '此公告还没有投票。'));
      else listBox.append(...rows);
    }
    async function load() {
      body.replaceChildren(loadingNote('正在读取投票…'));
      try {
        if (!live()) throw new Error('登录状态已变化，请重新打开。');
        const data = await request('/native/admin/polls');
        if (!live()) return;
        for (const view of Array.isArray(data?.items) ? data.items : []) if (validOptions(view)) items.set(view.id, view);
        body.replaceChildren(listBox, el('div', { class: 'helper-poll-actions' }, createButton), editorBox);
        paintList();
      } catch (error) {
        if (!dialog.isConnected) return;
        const retry = el('button', { type: 'button', class: 'btn btn-secondary helper-poll-submit', onclick: () => { void load(); } }, '重试');
        body.replaceChildren(errorNote(failureMessage(error)), el('div', { class: 'helper-poll-actions' }, retry));
      }
    }
    document.body.append(dialog);
    bridge.dialogs.add(record);
    dialog.showModal();
    void load();
  }

  function scanNative(request, token) {
    const identity = token();
    if (bridge.token !== identity) {
      for (const instance of [...bridge.instances.values()]) teardown(instance);
      for (const record of [...bridge.dialogs]) record.close();
      bridge.token = identity;
    }
    if (!identity) return;
    // Drop instances whose anchor went away with the popup, or whose link no longer matches.
    for (const instance of [...bridge.instances.values()]) {
      if (!instance.anchor.isConnected || pollIdOf(instance.anchor) !== instance.id) teardown(instance);
    }
    // A form dialog belongs to its announcement form: once that form is gone (saved,
    // cancelled, navigated away) or the identity changed, the dialog must not linger.
    for (const record of [...bridge.dialogs]) {
      if (!record.form?.isConnected || token() !== record.identity) record.close?.();
    }
    for (const anchor of document.querySelectorAll('.markdown-body a[href^="/custom/sub2api-helper-polls?poll="]')) {
      if (bridge.instances.has(anchor)) continue;
      const id = pollIdOf(anchor);
      const detail = id ? standaloneDetail(anchor) : null;
      if (!detail) continue;
      const kind = overlayKind(anchor);
      if (!kind) continue;
      const instance = {
        id, anchor, detail, mode: kind, failed: false, hidden: [], identity,
        token, controller: new AbortController(),
        container: el('div', { class: 'helper-poll-mount', 'data-helper-poll': id }),
      };
      // A paragraph the link has to itself folds away with it, so the card must live outside it.
      if (detail.solo) detail.paragraph.after(instance.container);
      else anchor.after(instance.container);
      bridge.instances.set(anchor, instance);
      void loadInstance(instance, request);
    }
    for (const form of document.querySelectorAll('form#announcement-form')) {
      if (bridge.forms.has(form) && form.querySelector('[data-helper-polls-tools]')) continue;
      const textarea = form.querySelector('textarea');
      if (!textarea) continue;
      bridge.forms.add(form);
      const open = el('button', {
        type: 'button', class: 'helper-poll-mini helper-poll-insert', title: '在公告正文中插入一个投票',
        onclick: () => {
          const current = form.querySelector('textarea');
          if (current) openFormDialog(current, request, token);
        },
      }, '插入投票');
      textarea.after(el('div', { class: 'helper-poll-tools', 'data-helper-polls-tools': 'true' },
        open, el('span', { class: 'helper-poll-meta' }, '投票保存为草稿，随公告发布后可见。')));
    }
  }

  window.helperPolls = {
    portal: (container, request, focusId) => portal(container, request, focusId),
    manage: (container, api) => manage(container, api),
    native: ({ request, token } = {}) => {
      if (typeof request !== 'function' || typeof token !== 'function') return;
      scanNative(request, token);
    },
  };
})();
