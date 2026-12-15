'use strict';
(() => {
  /* Plain-DOM stand-in for the official v0.2.27 pages the native bridge touches. Element order,
   * class lists, roles and Chinese strings follow that tag's KeysView.vue, GroupsView.vue,
   * DataTable.vue, BaseDialog.vue and UseKeyModal.vue; icons, the panels that only an OpenAI
   * group shows and long file bodies are shortened. Like Vue, an update patches existing nodes
   * in place and a false v-if keeps its comment. */
  const target = document.getElementById('fixture-table'), filters = document.getElementById('fixture-filters');
  let kind = location.pathname.split('/').pop();
  const firstRows = page => page === 'users' ? [7, 8] : page === 'groups' ? [3, 4, 5] : [1, 2];
  let ids = firstRows(kind);
  let showMobileID = true;
  const owned = new WeakSet();
  const node = (name, attrs, ...children) => {
    const n = document.createElement(name); owned.add(n);
    for (const [k, v] of Object.entries(attrs || {})) n.setAttribute(k, v);
    for (const child of children) if (child !== undefined && child !== null) n.append(child instanceof Node ? child : document.createTextNode(String(child)));
    return n;
  };
  const icon = (d, cls = 'w-4 h-4', outline = true) => {
    const s = document.createElementNS('http://www.w3.org/2000/svg', 'svg'); owned.add(s);
    for (const [k, v] of Object.entries(outline ? { viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', 'stroke-width': '1.5', class: cls } : { viewBox: '0 0 24 24', fill: 'currentColor', class: cls })) s.setAttribute(k, v);
    const p = document.createElementNS('http://www.w3.org/2000/svg', 'path'); owned.add(p);
    for (const [k, v] of Object.entries(outline ? { d, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' } : { d })) p.setAttribute(k, v);
    s.append(p); return s;
  };
  const GLYPH = {
    terminal: 'm6.75 7.5 3 2.25-3 2.25m4.5 0h3m-9 8.25h13.5A2.25 2.25 0 0 0 21 17.25V6.75A2.25 2.25 0 0 0 18.75 4.5H5.25A2.25 2.25 0 0 0 3 6.75v10.5A2.25 2.25 0 0 0 5.25 20.25Z',
    edit: 'M16.862 4.487l1.687-1.688a1.875 1.875 0 112.652 2.652L6.832 19.82a4.5 4.5 0 01-1.897 1.13l-2.685.8.8-2.685a4.5 4.5 0 011.13-1.897L16.863 4.487z',
    trash: 'M14.74 9l-.346 9m-4.788 0L9.26 9m9.968-3.21c.342.052.682.107 1.022.166m-1.022-.165L18.16 19.673a2.25 2.25 0 01-2.244 2.077H8.084a2.25 2.25 0 01-2.244-2.077L4.772 5.79m14.456 0a48.108 48.108 0 00-3.478-.397m-12 .562c.34-.059.68-.114 1.022-.165m0 0a48.11 48.11 0 013.478-.397m7.5 0v-.916c0-1.18-.91-2.164-2.09-2.201a51.964 51.964 0 00-3.32 0c-1.18.037-2.09 1.022-2.09 2.201v.916m7.5 0a48.667 48.667 0 00-7.5 0',
    copy: 'M8.25 7.5V6.108c0-1.135.845-2.098 1.976-2.192.373-.03.748-.057 1.123-.08M15.75 18H18a2.25 2.25 0 002.25-2.25V6.108c0-1.135-.845-2.098-1.976-2.192a48.424 48.424 0 00-1.123-.08M15.75 18.75v-1.875a3.375 3.375 0 00-3.375-3.375h-1.5a1.125 1.125 0 01-1.125-1.125v-1.5A3.375 3.375 0 006.375 7.5H5.25m11.9-3.664A2.251 2.251 0 0015 2.25h-1.5a2.251 2.251 0 00-2.15 1.586m5.8 0c.065.21.1.433.1.664v.75h-6V4.5c0-.231.035-.454.1-.664M6.75 7.5H4.875c-.621 0-1.125.504-1.125 1.125v12c0 .621.504 1.125 1.125 1.125h9.75c.621 0 1.125-.504 1.125-1.125V16.5a9 9 0 00-9-9z',
    upload: 'M3 16.5v2.25A2.25 2.25 0 005.25 21h13.5A2.25 2.25 0 0021 18.75V16.5m-13.5-9L12 3m0 0l4.5 4.5M12 3v13.5',
    ban: 'M18.364 18.364A9 9 0 005.636 5.636m12.728 12.728A9 9 0 015.636 5.636m12.728 12.728L5.636 5.636',
    dollar: 'M12 6v12m-3-2.818l.879.659c1.171.879 3.07.879 4.242 0 1.172-.879 1.172-2.303 0-3.182C13.536 12.219 12.768 12 12 12c-.725 0-1.45-.22-2.003-.659-1.106-.879-1.106-2.303 0-3.182s2.9-.879 4.006 0l.415.33M21 12a9 9 0 11-18 0 9 9 0 0118 0z',
    bolt: 'M3.75 13.5l10.5-11.25L12 10.5h8.25L9.75 21.75 12 13.5H3.75z',
    clipboard: 'M15.666 3.888A2.25 2.25 0 0013.5 2.25h-3c-1.03 0-1.9.693-2.166 1.638m7.332 0c.055.194.084.4.084.612v0a.75.75 0 01-.75.75H9a.75.75 0 01-.75-.75v0c0-.212.03-.418.084-.612m7.332 0c.646.049 1.288.11 1.927.184 1.1.128 1.907 1.077 1.907 2.185V19.5a2.25 2.25 0 01-2.25 2.25H6.75A2.25 2.25 0 014.5 19.5V6.257c0-1.108.806-2.057 1.907-2.185a48.208 48.208 0 011.927-.184',
    check: 'M5 13l4 4L19 7', x: 'M6 18L18 6M6 6l12 12',
    info: 'M11.25 11.25l.041-.02a.75.75 0 011.063.852l-.708 2.836a.75.75 0 001.063.853l.041-.021M21 12a9 9 0 11-18 0 9 9 0 0118 0zm-9-3.75h.008v.008H12V8.25z',
    circle: 'M12 9v3.75m9-.75a9 9 0 11-18 0 9 9 0 0118 0zm-9 3.75h.008v.008H12v-.008z',
    apple: 'M18.71 19.5c-.83 1.24-1.71 2.45-3.05 2.47-1.34.03-1.77-.79-3.29-.79-1.53 0-2 .77-3.27.82-1.31.05-2.3-1.32-3.14-2.53C4.25 17 2.94 12.45 4.7 9.39c.87-1.52 2.43-2.48 4.12-2.51 1.28-.02 2.5.87 3.29.87.78 0 2.26-1.07 3.81-.91.65.03 2.47.26 3.64 1.98-.09.06-2.17 1.28-2.15 3.81.03 3.02 2.65 4.03 2.68 4.04-.03.07-.42 1.44-1.38 2.83M13 3.5c.73-.83 1.94-1.46 2.94-1.5.13 1.17-.34 2.35-1.04 3.19-.69.85-1.83 1.51-2.95 1.42-.15-1.15.41-2.35 1.05-3.11z',
    windows: 'M3 12V6.75l6-1.32v6.48L3 12zm17-9v8.75l-10 .15V5.21L20 3zM3 13l6 .09v6.81l-6-1.15V13zm7 .25l10 .15V21l-10-1.91v-5.84z',
    sparkle: 'M9.813 15.904 9 18.75l-.813-2.846a4.5 4.5 0 0 0-3.09-3.09L2.25 12l2.846-.813a4.5 4.5 0 0 0 3.09-3.09L9 5.25l.813 2.846a4.5 4.5 0 0 0 3.09 3.09L15.75 12l-2.846.813a4.5 4.5 0 0 0-3.09 3.09ZM18.259 8.715 18 9.75l-.259-1.035a3.375 3.375 0 0 0-2.455-2.456L14.25 6l1.036-.259a3.375 3.375 0 0 0 2.455-2.456L18 2.25l.259 1.035a3.375 3.375 0 0 0 2.456 2.456L21.75 6l-1.035.259a3.375 3.375 0 0 0-2.456 2.456ZM16.894 20.567 16.5 21.75l-.394-1.183a2.25 2.25 0 0 0-1.423-1.423L13.5 18.75l1.183-.394a2.25 2.25 0 0 0 1.423-1.423l.394-1.183.394 1.183a2.25 2.25 0 0 0 1.423 1.423l1.183.394-1.183.394a2.25 2.25 0 0 0-1.423 1.423Z',
    refresh: 'M16.023 9.348h4.992v-.001M2.985 19.644v-4.992m0 0h4.992m-4.993 0l3.181 3.183a8.25 8.25 0 0013.803-3.7M4.031 9.865a8.25 8.25 0 0113.803-3.7l3.181 3.182m0-4.991v4.99',
  };

  /* #cell-name of AccountsView.vue (v0.2.27): the account name and, for an API-key account, the
   * site's own "sync" button on one line; the sign-in address under them. The Helper puts its clock
   * right after that button. synced says how many of those buttons an account's row has, in which
   * language; an account not named there has none, as an OAuth account has none on the site. */
  const SYNC = ['同步并保存上游分组名称与备注', 'Sync and save upstream group name and notes'];
  const synced = new Map([[1, {}], [33, {}]]);
  function accountName(id) {
    const setting = synced.get(Number(id)), buttons = [];
    for (let n = 0; n < (setting ? setting.count || 1 : 0); n++) {
      const label = SYNC[setting.lang === 'en' ? 1 : 0];
      const b = node('button', { type: 'button', class: 'inline-flex h-6 w-6 shrink-0 items-center justify-center rounded text-blue-600 hover:bg-blue-50 disabled:opacity-50 dark:text-blue-400 dark:hover:bg-blue-900/30', title: label, 'aria-label': label }, icon(GLYPH.refresh, 'h-3 w-3'));
      b.addEventListener('click', event => { event.stopPropagation(); window.fixture.syncClicks++; });
      buttons.push(b);
    }
    return node('div', { class: 'flex flex-col' },
      node('div', { class: 'flex items-center gap-1' }, node('span', { class: 'font-medium text-gray-900 dark:text-white' }, '重复显示名称'), ...buttons),
      node('span', { class: 'text-xs text-gray-500 dark:text-gray-400 truncate max-w-[200px]' }, `demo-account-${id}@example.invalid`));
  }

  /* Rows. A key carries a synthetic key and the group it is bound to right now. */
  const SITE = 'https://gateway.fixture.invalid'; // publicSettings.api_base_url
  const GROUPS = { 3: { id: 3, name: 'Gemini 分组', platform: 'gemini' }, 4: { id: 4, name: 'Claude 分组', platform: 'anthropic' }, 5: { id: 5, name: 'Codex 分组', platform: 'openai' } };
  const keyGroups = new Map([[1, 3], [2, 4], [33, 3]]);
  const apiKey = id => `sk-fixture-${id}-synthetic-not-a-real-key-0000`;
  const keyOf = id => { const bound = keyGroups.get(Number(id)); return { id: Number(id), name: `密钥 ${id}`, key: apiKey(id), group: (bound && typeof bound === 'object' ? bound : GROUPS[bound]) || null }; };
  const COLUMN = { users: ['ID', '名称', '操作'], accounts: ['ID', '名称', '操作'], groups: ['ID', '名称', '平台', '操作'], keys: ['ID', 'API 密钥', '名称', '分组', '状态', '操作'] };
  const TD = 'whitespace-nowrap px-4 py-4 text-sm text-gray-900 dark:text-gray-100';
  const ROW_BUTTON = 'flex flex-col items-center gap-0.5 rounded-lg p-1.5 text-gray-500 transition-colors';
  const HOVER = {
    gray: 'hover:bg-gray-100 hover:text-primary-600 dark:hover:bg-dark-700 dark:hover:text-primary-400',
    green: 'hover:bg-green-50 hover:text-green-600 dark:hover:bg-green-900/20 dark:hover:text-green-400',
    blue: 'hover:bg-blue-50 hover:text-blue-600 dark:hover:bg-blue-900/20 dark:hover:text-blue-400',
    yellow: 'hover:bg-yellow-50 hover:text-yellow-600 dark:hover:bg-yellow-900/20 dark:hover:text-yellow-400',
    red: 'hover:bg-red-50 hover:text-red-600 dark:hover:bg-red-900/20 dark:hover:text-red-400',
    purple: 'hover:bg-gray-100 hover:text-purple-600 dark:hover:bg-dark-700 dark:hover:text-purple-400',
    orange: 'hover:bg-gray-100 hover:text-orange-600 dark:hover:bg-dark-700 dark:hover:text-orange-400',
  };
  function rowButton(label, glyph, hover, attrs = {}) {
    const b = node('button', { class: `${ROW_BUTTON} ${hover}`, ...attrs }, icon(glyph), node('span', { class: 'text-xs' }, label));
    b.addEventListener('click', () => { window.fixture.nativeClicks++; });
    return b;
  }
  /* The row action menu of UsersView.vue: teleported to <body>, one py-1 list whose last item is the red
   * delete behind a divider, closed by any click outside it (the fixture's items only record that they ran). */
  let userMenu = null;
  const MENU_BTN = 'flex w-full items-center gap-2 px-4 py-2 text-sm text-gray-700 hover:bg-gray-100 dark:text-gray-300 dark:hover:bg-dark-700';
  function closeUserMenu() { userMenu?.remove(); userMenu = null; }
  function openUserMenu(id, event) {
    closeUserMenu();
    const item = (label, cls = MENU_BTN) => { const b = node('button', { class: cls }, label); b.addEventListener('click', e => { e.stopPropagation(); window.fixture.menuClicks.push(label + ':' + id); closeUserMenu(); if (label === '充值') openBalanceModal(id); }); return b; };
    const divider = () => node('div', { class: 'my-1 border-t border-gray-100 dark:border-dark-700' });
    const list = node('div', { class: 'py-1' }, item('API密钥'), item('分组'), divider(), item('充值'), item('退款'), item('平台限额'), item('充值记录'), divider(),
      item('删除', 'flex w-full items-center gap-2 px-4 py-2 text-sm text-red-600 hover:bg-red-50 dark:text-red-400 dark:hover:bg-red-900/20'));
    userMenu = node('div', { class: 'action-menu-content fixed z-[9999] w-48 rounded-lg bg-white shadow-lg' }, list);
    // UsersView.vue's openActionMenu, verbatim: fixed 240px height estimate whatever the real height is.
    const menuWidth = 200, menuHeight = 240, padding = 8;
    const rect = event?.currentTarget?.getBoundingClientRect?.() || { left: 300, top: 120, bottom: 150, width: 40 };
    let left, top;
    if (window.innerWidth < 768) {
      left = Math.max(padding, Math.min(rect.left + rect.width / 2 - menuWidth / 2, window.innerWidth - menuWidth - padding));
      top = rect.bottom + 4;
      if (top + menuHeight > window.innerHeight - padding) { top = rect.top - menuHeight - 4; if (top < padding) top = padding; }
    } else {
      left = Math.max(padding, Math.min((event?.clientX ?? 450) - menuWidth, window.innerWidth - menuWidth - padding));
      top = event?.clientY ?? 120;
      if (top + menuHeight > window.innerHeight - padding) top = window.innerHeight - menuHeight - padding;
    }
    userMenu.style.top = `${top}px`; userMenu.style.left = `${left}px`; // CSSOM, not a style attribute: the page's CSP forbids those
    document.body.append(userMenu);
  }
  /* UserBalanceModal.vue: a dialog holding the official form#balance-form. A submit is only recorded; the dialog
   * closes after 30 ms, or stays open while fixture.balanceStay is set (a refused top-up). */
  function openBalanceModal(id) {
    const form = node('form', { id: 'balance-form' }, node('input', { type: 'text', name: 'amount', value: '1' }), node('button', { type: 'submit', class: 'btn btn-primary' }, '确认充值'));
    const overlay = node('div', { class: 'modal-overlay fixture-balance', role: 'dialog', 'aria-modal': 'true' }, node('div', { class: 'modal-content' }, form));
    form.addEventListener('submit', event => {
      event.preventDefault(); window.fixture.balanceSubmits.push(id);
      if (!window.fixture.balanceStay) setTimeout(() => overlay.remove(), 30);
    });
    document.body.append(overlay);
  }
  document.addEventListener('click', event => { if (userMenu && !userMenu.contains(event.target)) closeUserMenu(); });
  // #cell-actions of the user and account lists (compact), of GroupsView and of KeysView.
  function nativeActions(id) {
    const group = node('div', { class: 'flex items-center gap-1' }), current = typeof id === 'function' ? id : () => id;
    if (kind === 'users' || kind === 'accounts') {
      for (const label of ['编辑', '更多']) {
        const b = node('button', { type: 'button', class: 'btn btn-ghost btn-sm' }, label);
        b.addEventListener('click', event => {
          if (kind === 'users' && label === '更多') { event.stopPropagation(); openUserMenu(current(), event); return; }
          window.fixture.nativeClicks++;
        }); group.append(b);
      }
      return group;
    }
    if (kind === 'groups') group.append(
      rowButton('编辑', GLYPH.edit, HOVER.gray),
      rowButton('复制', GLYPH.copy, HOVER.gray, { 'data-testid': 'group-duplicate', title: '复制' }),
      rowButton('专属倍率', GLYPH.dollar, HOVER.purple, { 'data-testid': 'group-rate-multipliers' }),
      rowButton('专属 RPM', GLYPH.bolt, HOVER.orange, { 'data-testid': 'group-rpm-overrides' }),
      rowButton('删除', GLYPH.trash, HOVER.red));
    else {
      const use = rowButton('使用密钥', GLYPH.terminal, HOVER.green);
      use.addEventListener('click', () => openUseKeyModal(keyOf(current()), true));
      group.append(use, rowButton('导入到 CCS', GLYPH.upload, HOVER.blue), rowButton('禁用', GLYPH.ban, HOVER.yellow), rowButton('编辑', GLYPH.edit, HOVER.gray), rowButton('删除', GLYPH.trash, HOVER.red));
    }
    return group;
  }
  const shownKey = new WeakMap(); // table row → the key it shows now
  function desktopCells(row, id) {
    const cells = [], key = keyOf(id);
    if (kind === 'keys') cells.push(node('td', { class: 'w-11 min-w-11 px-3 py-4 text-center' }, node('input', { type: 'checkbox', 'data-test': 'select-row', 'aria-label': '选择密钥' })));
    for (const name of COLUMN[kind]) {
      const td = node('td', { class: TD });
      if (name === 'ID') td.append(node('span', { class: 'font-mono text-xs text-gray-500 dark:text-gray-400' }, kind === 'users' || kind === 'accounts' ? String(id) : `#${id}`));
      else if (name === '名称') {
        if (kind === 'accounts') td.append(accountName(id));
        else td.append(node('span', { class: 'font-medium text-gray-900 dark:text-white' }, kind === 'keys' ? key.name : kind === 'groups' ? GROUPS[id]?.name || `分组 ${id}` : '重复显示名称'));
      }
      else if (name === 'API 密钥') td.append(node('div', { class: 'flex items-center gap-2' }, node('code', { class: 'code text-xs' }, 'sk-fix…0000'), node('button', { class: 'rounded-lg p-1 transition-colors text-gray-400 hover:bg-gray-100 hover:text-gray-600 dark:hover:bg-dark-700 dark:hover:text-gray-300', title: '复制到剪贴板' }, icon(GLYPH.clipboard))));
      else if (name === '分组') td.append(node('div', { class: 'group/dropdown relative' }, node('button', { class: '-mx-2 -my-1 flex cursor-pointer items-center gap-2 rounded-lg px-2 py-1 transition-all duration-200 hover:bg-gray-100 dark:hover:bg-dark-700', title: '点击更换分组' },
        key.group ? node('span', { class: 'text-sm font-medium text-gray-900 dark:text-white' }, key.group.name) : node('span', { class: 'text-sm text-gray-400 dark:text-dark-500' }, '无分组'),
        node('span', { class: 'text-xs text-gray-500 dark:text-gray-400' }, '选择分组'))));
      else if (name === '平台') td.append(node('span', { class: 'text-sm text-gray-700 dark:text-gray-300' }, GROUPS[id]?.platform || 'anthropic'));
      else if (name === '状态') td.append(node('span', { class: 'badge badge-success' }, '活跃'));
      else td.append(nativeActions(() => shownKey.get(row)));
      cells.push(td);
    }
    return cells;
  }
  function mobileValue(id, name) {
    const group = keyOf(id).group;
    if (name === 'id') return `#${id}`;
    if (name === 'email') return '重复显示名称';
    if (name === 'name') return kind === 'accounts' ? accountName(id) : '重复显示名称';
    if (name === 'key') return 'sk-fix…0000';
    if (name === 'group') return group?.name || '无分组';
    return name === 'status' ? '活跃' : GROUPS[id]?.platform || 'anthropic';
  }
  function render() {
    target.replaceChildren(); filters.replaceChildren();
    const search = { groups: '搜索分组...', keys: '搜索名称或Key...' }[kind];
    if (search) filters.append(node('div', { class: 'layout-section-fixed' }, node('div', { class: 'flex flex-1 flex-wrap items-center gap-3' }, node('div', { class: 'relative w-full sm:w-64' }, node('input', { type: 'text', placeholder: search, class: 'input pl-10' })))));
    const wrap = node('div', { class: 'table-wrapper fixture-desktop' }), table = node('table', { class: 'w-full' }), head = node('thead'), hrow = node('tr'), body = node('tbody');
    if (kind === 'keys') hrow.append(node('th', { scope: 'col', class: 'sticky-header-cell w-11 min-w-11 px-3 py-3 text-center' }));
    for (const label of COLUMN[kind]) hrow.append(node('th', { scope: 'col', class: 'sticky-header-cell py-3 text-left text-xs font-medium uppercase tracking-wider text-gray-500 dark:text-dark-400' }, label));
    for (const id of ids) { const tr = node('tr', { 'data-row-id': String(id), 'data-index': String(ids.indexOf(id)) }); shownKey.set(tr, id); tr.append(...desktopCells(tr, id)); body.append(tr); }
    head.append(hrow); table.append(head, body); wrap.append(table); target.append(wrap);
    const mobile = node('div', { class: 'fixture-mobile' });
    const fields = kind === 'keys' ? [['key', 'API 密钥'], ['name', '名称'], ['group', '分组'], ['status', '状态']] : kind === 'groups' ? [['name', '名称'], ['platform', '平台']] : [[kind === 'users' ? 'email' : 'name', '名称']];
    for (const id of ids) {
      const card = node('div', { class: 'fixture-mobile-card rounded-lg border border-gray-200' }), content = node('div', { class: 'space-y-3' });
      for (const [name, label] of [...(showMobileID ? [['id', 'ID']] : []), ...fields]) {
        content.append(node('div', { 'data-field': name, class: 'flex min-w-0 items-start justify-between gap-4' },
          node('span', { class: 'text-xs font-medium uppercase tracking-wider text-gray-500 dark:text-dark-400' }, label),
          node('div', { class: 'min-w-0 max-w-full text-right text-sm text-gray-900 dark:text-gray-100' }, mobileValue(id, name))));
      }
      content.append(node('div', { class: 'border-t border-gray-200 pt-3 dark:border-dark-700' }, nativeActions(id)));
      card.append(content); mobile.append(card);
    }
    target.append(mobile);
  }

  /* UseKeyModal.vue inside BaseDialog.vue. */
  const ZH = {
    title: '使用 API 密钥', close: '关闭', copy: '复制', copied: '已复制',
    description: '将以下环境变量添加到您的终端配置文件或直接在终端中运行。',
    note: '这些环境变量将在当前终端会话中生效。如需永久配置，请将其添加到 ~/.bashrc、~/.zshrc 或相应的配置文件中。',
    claudeSettingsHint: '用户级持久配置。此文件包含 API 密钥，请勿提交到项目仓库。',
    noGroupTitle: '请先分配分组',
    noGroupDescription: '此 API 密钥尚未分配分组，请先在密钥列表中点击分组列进行分配，然后才能查看使用配置。',
    geminiDescription: '将以下环境变量添加到您的终端配置文件或直接在终端中运行，以配置 Gemini CLI 访问。',
    geminiModelComment: '如果你有 Gemini 3 权限可以填：gemini-3-pro-preview',
    openaiDescription: '将以下配置文件添加到 Codex CLI 配置目录中。',
    openaiConfigTomlHint: '请确保以下内容位于 config.toml 文件的开头部分',
    openaiNote: '请确保配置目录存在。macOS/Linux 用户可运行 mkdir -p ~/.codex 创建目录。',
    openaiNoteWindows: '按 Win+R，输入 %userprofile%\\.codex 打开配置目录。如目录不存在，请先手动创建。',
    routedCodexDescription: '使用当前路由分组的完整模型目录配置 Codex。',
    routedCodexConfigTomlHint: '保存 config.toml 后重启 Codex，客户端会加载远程目录。使用本地文件模式时，还需下载目录并保存到配置中的路径。',
    routedCodexNote: '启动 Codex 前先导出 SUB2API_API_KEY。下载的目录只包含模型元数据，不包含 API Key。',
    opencodeHint: '配置文件路径：~/.config/opencode/opencode.json（或 opencode.jsonc），不存在需手动创建。可使用默认 provider（openai/anthropic/google）或自定义 provider_id。API Key 支持直接配置或通过客户端 /connect 命令配置。示例仅供参考，模型与选项可按需调整。',
  };
  const CLI = { claude: 'Claude Code', gemini: 'Gemini CLI', codex: 'Codex CLI', codexWs: 'Codex CLI (WebSocket)', opencode: 'OpenCode', grok: 'Grok CLI' };
  const TAB_ON = 'border-primary-500 text-primary-600 dark:text-primary-400', TAB_OFF = 'border-transparent text-gray-500 hover:text-gray-700 hover:border-gray-300 dark:text-gray-400 dark:hover:text-gray-300';
  const SHELLS = [['unix', 'macOS / Linux'], ['cmd', 'Windows CMD'], ['powershell', 'PowerShell']], OPENAI_SHELLS = [['unix', 'macOS / Linux'], ['windows', 'Windows']];
  const ROUTED = ['openai', 'grok', 'deepseek', 'minimax', 'composite'];
  const files = m => {
    const { base, key, tab, platform } = m, windows = tab === 'windows', folder = windows ? '%userprofile%\\.codex' : '~/.codex'; // key: the secret the modal shows
    if (m.client === 'opencode') {
      const provider = platform === 'gemini' ? 'google' : platform === 'openai' ? 'openai' : 'anthropic';
      const models = platform === 'gemini' ? { 'gemini-2.5-pro': { name: 'Gemini 2.5 Pro', limit: { context: 2097152, output: 65536 } } } : { 'claude-sonnet-4-6': { name: 'Claude 4.6 Sonnet', limit: { context: 200000, output: 64000 } } };
      return [{ path: 'opencode.json', hint: ZH.opencodeHint, content: JSON.stringify({ provider: { [provider]: { npm: `@ai-sdk/${provider}`, options: { baseURL: platform === 'gemini' ? `${base}/v1beta` : m.api, apiKey: key }, models } }, $schema: 'https://opencode.ai/config.json' }, null, 2) }];
    }
    if (m.client === 'codex' || m.client === 'codexWs') { // generateRoutedCodexFiles / generateOpenAIFiles
      const own = platform === 'openai', model = own ? 'gpt-6.1-sol' : { anthropic: 'claude-sonnet-4-6', gemini: 'gemini-2.5-pro' }[platform] || 'claude-sonnet-4-6', label = own ? 'OpenAI' : platform[0].toUpperCase() + platform.slice(1);
      return [
        { path: windows ? 'PowerShell' : 'Terminal', content: `${windows ? '$env:' : 'export '}SUB2API_API_KEY="${key}"` },
        { path: `${folder}/config.toml`, hint: own ? ZH.openaiConfigTomlHint : ZH.routedCodexConfigTomlHint, content: `model_provider = "${own ? 'OpenAI' : 'sub2api'}"\nmodel = "${model}"\nreview_model = "${model}"\n\n[model_providers.${own ? 'OpenAI' : 'sub2api'}]\nname = "${own ? 'OpenAI' : `Sub2API ${label}`}"\nbase_url = "${m.api}"\nmodel_catalog_url = "${m.api}/codex/models"\nwire_api = "responses"\n${own ? '' : 'env_key = "SUB2API_API_KEY"\nrequires_openai_auth = false\nsupports_websockets = false\n\n[features]\napi_key_model_discovery = true\n'}` },
      ];
    }
    const shell = { unix: 'Terminal', cmd: 'Command Prompt', powershell: 'PowerShell' }[tab], lead = { unix: 'export ', cmd: 'set ', powershell: '$env:' }[tab];
    const quote = tab === 'cmd' ? value => value : value => `"${value}"`;
    if (platform === 'gemini') { // generateGeminiCliContent, with its highlighted spans
      const model = 'gemini-2.0-flash', comment = ZH.geminiModelComment, token = (cls, value) => `<span class="${cls}">${value}</span>`;
      const keyword = `text-emerald-300 ${lead.trim()}`, variable = name => `text-sky-200 ${name}`, string = value => `text-amber-200 ${quote(value)}`;
      return [{ path: shell, content: `${lead}GOOGLE_GEMINI_BASE_URL=${quote(base)}\n${lead}GEMINI_API_KEY=${quote(key)}\n${lead}GEMINI_MODEL=${quote(model)}  # ${comment}`,
        highlighted: [[keyword, variable('GOOGLE_GEMINI_BASE_URL'), string(base)], [keyword, variable('GEMINI_API_KEY'), string(key)], [keyword, variable('GEMINI_MODEL'), string(model)]]
          .map(parts => parts.map(part => token(...part.split(' '))).join(lead.trim() === '$env:' ? '' : ' ')).join('\n') }];
    }
    return [ // generateAnthropicFiles
      { path: shell, content: `${lead}ANTHROPIC_BASE_URL=${quote(base)}\n${lead}ANTHROPIC_AUTH_TOKEN=${quote(key)}\n${lead}CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` },
      { path: tab === 'unix' ? '~/.claude/settings.json' : '%USERPROFILE%\\.claude\\settings.json', hint: ZH.claudeSettingsHint, content: JSON.stringify({ $schema: 'https://json.schemastore.org/claude-code-settings.json', env: { ANTHROPIC_BASE_URL: base, ANTHROPIC_AUTH_TOKEN: key, CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC: '1' } }, null, 2) },
    ];
  };
  function clientsOf(key) {
    if (!key.group) return [];
    const tabs = key.group.claude_code_only ? ['claude'] : { openai: ['codex', 'codexWs', 'opencode'], gemini: ['gemini', 'codex', 'opencode'], grok: ['grok', 'claude', 'codex', 'opencode'] }[key.group.platform] || ['claude', 'codex', 'opencode'];
    return tabs.map(id => ({ id, label: CLI[id] }));
  }
  const routedCodex = m => m.client === 'codex' && !ROUTED.includes(m.platform);
  const descriptionOf = m => routedCodex(m) ? ZH.routedCodexDescription : m.platform === 'openai' && m.client !== 'claude' ? ZH.openaiDescription : m.platform === 'gemini' ? ZH.geminiDescription : ZH.description;
  const noteOf = m => routedCodex(m) ? ZH.routedCodexNote : m.platform === 'openai' && m.client !== 'claude' ? (m.tab === 'windows' ? ZH.openaiNoteWindows : ZH.openaiNote) : ZH.note;
  function patchTabs(nav, items, active, pick, glyphOf) {
    const have = nav.tabButtons || (nav.tabButtons = new Map());
    for (const [id, button] of have) if (!items.some(item => item.id === id)) { button.remove(); have.delete(id); }
    items.forEach((item, n) => {
      let button = have.get(item.id);
      if (!button) {
        button = node('button', { type: 'button' }, node('span', { class: 'flex items-center gap-2' }));
        button.addEventListener('click', () => pick(item.id));
        nav.insertBefore(button, items.slice(n + 1).map(other => have.get(other.id)).find(Boolean) || null);
        have.set(item.id, button);
      }
      button.className = `whitespace-nowrap py-2.5 px-1 border-b-2 font-medium text-sm transition-colors ${item.id === active ? TAB_ON : TAB_OFF}`;
      button.firstElementChild.replaceChildren(icon(glyphOf(item.id)), document.createTextNode(item.label));
    });
  }
  async function copyFile(m, content, index) { // composables/useClipboard.ts
    const fallback = () => {
      const area = document.createElement('textarea'); area.value = content; area.setAttribute('readonly', 'true');
      area.style.cssText = 'position:fixed;left:0;top:0;width:1px;height:1px;opacity:0;pointer-events:none'; document.body.append(area);
      area.focus({ preventScroll: true }); area.select(); area.setSelectionRange(0, area.value.length);
      let ok = false; try { ok = document.execCommand('copy'); } catch (_) { /* ignored */ } area.remove(); return ok;
    };
    let ok = false;
    if (navigator.clipboard && window.isSecureContext) { try { await navigator.clipboard.writeText(content); ok = true; } catch (_) { ok = fallback(); } } else ok = fallback();
    if (!ok || modal !== m) return;
    m.copied = index; renderModal(m);
    setTimeout(() => { m.copied = null; if (modal === m) renderModal(m); }, 2000);
  }
  const REGIONS = [
    { name: 'description', when: () => true, build: () => node('p', { class: 'text-sm text-gray-600 dark:text-gray-400' }), update: (el, m) => { el.textContent = descriptionOf(m); } },
    { name: 'clients', when: m => m.clients.length > 0, build: () => node('div', { class: 'overflow-x-auto border-b border-gray-200 dark:border-dark-700' }, node('nav', { class: '-mb-px flex min-w-max gap-4 sm:gap-6', 'aria-label': 'Client' })),
      update: (el, m) => patchTabs(el.firstElementChild, m.clients, m.client, id => { m.client = id; renderModal(m); }, id => id === 'gemini' ? GLYPH.sparkle : GLYPH.terminal) },
    { name: 'shells', when: m => m.shells.length > 0, build: () => node('div', { class: 'overflow-x-auto border-b border-gray-200 dark:border-dark-700' }, node('nav', { class: '-mb-px flex min-w-max gap-4', 'aria-label': 'Tabs' })),
      update: (el, m) => patchTabs(el.firstElementChild, m.shells, m.tab, id => { m.tab = id; renderModal(m); }, id => id === 'unix' ? GLYPH.apple : GLYPH.windows) },
    { name: 'blocks', when: () => true, build: () => node('div', { class: 'space-y-4' }), update: (list, m) => {
      const current = files(m); // v-for over files, patched by position
      [...list.children].slice(current.length).forEach(extra => extra.remove());
      current.forEach((file, index) => {
        let item = list.children[index];
        if (!item) {
          const copy = node('button', { type: 'button' }), pre = node('pre', { class: 'p-4 text-sm font-mono text-gray-100 overflow-x-auto' }, node('code'));
          const header = node('div', { class: 'flex items-center justify-between px-4 py-2 bg-gray-800 dark:bg-dark-800 border-b border-gray-700 dark:border-dark-700' }, node('span', { class: 'min-w-0 truncate text-xs text-gray-400 font-mono' }), copy);
          item = node('div', { class: 'relative' }, node('div', { class: 'bg-gray-900 dark:bg-dark-900 rounded-xl overflow-hidden' }, header, pre));
          copy.addEventListener('click', () => copyFile(m, files(m)[index].content, index));
          list.append(item);
        }
        const box = item.lastElementChild;
        let hint = item.firstElementChild === box ? null : item.firstElementChild;
        if (file.hint) { if (!hint) { hint = node('p', { class: 'text-xs text-amber-600 dark:text-amber-400 mb-1.5 flex items-center gap-1' }); item.prepend(hint); } hint.replaceChildren(icon(GLYPH.circle, 'h-4 w-4 flex-shrink-0'), document.createTextNode(file.hint)); }
        else hint?.remove();
        const header = box.firstElementChild, copy = header.lastElementChild, copied = m.copied === index;
        header.firstElementChild.textContent = file.path;
        copy.className = `flex flex-shrink-0 items-center gap-1.5 px-2.5 py-1 text-xs font-medium rounded-lg transition-colors ${copied ? 'bg-green-500/20 text-green-400' : 'bg-gray-700 hover:bg-gray-600 text-gray-300 hover:text-white'}`;
        copy.replaceChildren(icon(copied ? GLYPH.check : GLYPH.clipboard, 'w-3.5 h-3.5'), document.createTextNode(copied ? ZH.copied : ZH.copy));
        const code = box.lastElementChild.firstElementChild;
        if (file.highlighted) { code.innerHTML = file.highlighted; for (const el of code.querySelectorAll('*')) owned.add(el); } else code.textContent = file.content;
      });
    } },
    { name: 'note', when: m => m.client !== 'opencode', build: () => node('div', { class: 'flex items-start gap-3 p-3 rounded-lg bg-blue-50 dark:bg-blue-900/20 border border-blue-100 dark:border-blue-800' }, icon(GLYPH.info, 'h-5 w-5 text-blue-500 flex-shrink-0 mt-0.5'), node('p', { class: 'text-sm text-blue-700 dark:text-blue-300' })),
      update: (el, m) => { el.lastElementChild.textContent = noteOf(m); } },
  ];
  function renderModal(m) {
    const shells = m.client === 'opencode' ? [] : ['codex', 'codexWs', 'grok'].includes(m.client) ? OPENAI_SHELLS : SHELLS;
    m.shells = shells.map(([id, label]) => ({ id, label }));
    if (!shells.some(([id]) => id === m.tab)) m.tab = 'unix';
    REGIONS.forEach((region, n) => {
      let slot = m.slots.get(region.name);
      const next = REGIONS.slice(n + 1).map(later => m.slots.get(later.name)).find(Boolean);
      if (region.when(m)) {
        if (!slot) { slot = region.build(m); m.wrapper.insertBefore(slot, next || m.wrapper.lastChild); m.slots.set(region.name, slot); }
        else if (slot.nodeType === 8) { const fresh = region.build(m); slot.replaceWith(fresh); slot = fresh; m.slots.set(region.name, fresh); }
        region.update(slot, m);
      } else if (!slot) { slot = document.createComment('v-if'); m.wrapper.insertBefore(slot, next || m.wrapper.lastChild); m.slots.set(region.name, slot); }
      else if (slot.nodeType !== 8) { const comment = document.createComment('v-if'); slot.replaceWith(comment); m.slots.set(region.name, comment); }
    });
    guardKey(m);
  }
  let modal = null, dialogCounter = 0;
  const openDialogs = new Set(), CLOSE_ON_CLICK_OUTSIDE = false;
  function openUseKeyModal(key, viaClick) {
    if (modal) modal.overlay.remove();
    const m = modal = { key: key.key, platform: key.group?.platform || null, client: 'codex', tab: 'unix', copied: null, slots: new Map(), viaClick: !!viaClick, leaving: false };
    m.clients = clientsOf(key); m.client = key.group?.claude_code_only ? 'claude' : { openai: 'codex', gemini: 'gemini' }[m.platform] || 'claude';
    m.base = SITE; m.api = SITE + '/v1';
    const id = `modal-title-${++dialogCounter}`, title = node('h3', { id, class: 'modal-title' }, ZH.title);
    const close = node('button', { class: '-mr-2 rounded-xl p-2 text-gray-400 transition-colors hover:bg-gray-100 hover:text-gray-600 focus:outline-none focus-visible:ring-2 focus-visible:ring-primary-500/30 focus-visible:ring-offset-2 dark:text-dark-500 dark:hover:bg-dark-700 dark:hover:text-dark-300 dark:focus-visible:ring-offset-dark-900', 'aria-label': 'Close modal' }, icon(GLYPH.x, 'w-5 h-5'));
    const body = node('div', { class: 'modal-body' }), wrapper = node('div', { class: 'space-y-4' });
    const overlay = node('div', { class: 'modal-overlay', role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': id });
    body.append(wrapper);
    overlay.append(node('div', { class: 'modal-content w-full sm:max-w-2xl md:max-w-3xl lg:max-w-4xl' },
      node('div', { class: 'modal-header' }, title, close), body,
      node('div', { class: 'modal-footer' }, node('div', { class: 'flex justify-end' }, node('button', { class: 'btn btn-secondary' }, ZH.close)))));
    Object.assign(m, { id, overlay, body, wrapper });
    if (m.platform) { wrapper.append(document.createTextNode(''), document.createTextNode('')); renderModal(m); }
    else wrapper.append(node('div', { class: 'flex items-start gap-3 p-4 rounded-lg bg-yellow-50 dark:bg-yellow-900/20 border border-yellow-200 dark:border-yellow-800' }, icon(GLYPH.circle, 'w-5 h-5 text-yellow-500 flex-shrink-0 mt-0.5'),
      node('div', {}, node('p', { class: 'text-sm font-medium text-yellow-800 dark:text-yellow-200' }, ZH.noGroupTitle), node('p', { class: 'text-sm text-yellow-700 dark:text-yellow-300 mt-1' }, ZH.noGroupDescription))));
    const previous = document.activeElement, footer = overlay.querySelector('.modal-footer button');
    for (const button of [close, footer]) button.addEventListener('click', () => closeUseKeyModal());
    // BaseDialog's closeOnClickOutside is off, so a click on the backdrop does nothing.
    overlay.addEventListener('click', event => { if (event.target === overlay && CLOSE_ON_CLICK_OUTSIDE) closeUseKeyModal(); });
    m.previous = previous;
    openDialogs.add(id); document.body.classList.add('modal-open');
    overlay.classList.add('modal-enter-from', 'modal-enter-active'); document.body.append(overlay);
    // fixture.decoy: an unrelated dialog that opens at the same moment.
    if (window.fixture.decoy) { m.decoy = node('div', { class: 'modal-overlay', role: 'dialog', 'aria-modal': 'true' }); document.body.append(m.decoy); }
    // BaseDialog focuses its first control; <Transition name="modal"> plays the enter classes.
    setTimeout(() => close.focus(), 0);
    requestAnimationFrame(() => requestAnimationFrame(() => { overlay.classList.remove('modal-enter-from'); overlay.classList.add('modal-enter-to'); setTimeout(() => overlay.classList.remove('modal-enter-active', 'modal-enter-to'), 250); }));
  }
  function closeUseKeyModal() {
    const m = modal;
    if (!m || m.leaving) return;
    m.leaving = true; openDialogs.delete(m.id); document.body.classList.toggle('modal-open', openDialogs.size > 0);
    if (m.previous && typeof m.previous.focus === 'function') m.previous.focus();
    // <Transition name="modal">: the overlay leaves when its 200 ms opacity transition ends.
    m.overlay.classList.add('modal-leave-from', 'modal-leave-active');
    requestAnimationFrame(() => requestAnimationFrame(() => { m.overlay.classList.remove('modal-leave-from'); m.overlay.classList.add('modal-leave-to'); }));
    setTimeout(() => { if (modal === m) modal = null; m.overlay.remove(); m.decoy?.remove(); }, 200);
  }
  document.addEventListener('keydown', event => { if (event.key === 'Escape' && modal && !modal.leaving && [...openDialogs].at(-1) === modal.id) closeUseKeyModal(); });

  /* Every official file body shows the member's key. A read of one of those bodies, or of a node
   * containing one, that is made from the Helper script is recorded for the regression to check. */
  const keyReads = [];
  let listening = true;
  function watch(subject, names) {
    for (const name of names) {
      let proto = subject, descriptor;
      while (proto && !(descriptor = Object.getOwnPropertyDescriptor(proto, name))) proto = Object.getPrototypeOf(proto);
      if (!descriptor?.get || !descriptor.configurable) continue;
      Object.defineProperty(subject, name, { configurable: true, enumerable: descriptor.enumerable,
        get() { const value = descriptor.get.call(this); if (listening && value && new Error().stack.includes('/_helper/native.js')) keyReads.push(`${subject.nodeName}.${name}`); return value; },
        ...(descriptor.set ? { set(value) { descriptor.set.call(this, value); } } : {}) });
    }
  }
  function guardKey(m) {
    const TEXT = ['textContent', 'innerText', 'innerHTML', 'outerHTML'];
    for (const code of m.wrapper.querySelectorAll('pre, code, code *')) watch(code, TEXT);
    for (const code of m.wrapper.querySelectorAll('pre')) for (const walker = document.createTreeWalker(code, NodeFilter.SHOW_TEXT); walker.nextNode();) watch(walker.currentNode, ['data', 'nodeValue', 'textContent', 'wholeText']);
    for (const box of [m.wrapper, m.body, m.overlay, ...m.wrapper.querySelectorAll('.space-y-4, .relative, .bg-gray-900')]) watch(box, TEXT);
  }
  // What the Helper put into the dialog, outermost first: empty unless a guide was folded in.
  function foreign(m) {
    const list = [], visit = parent => { for (const child of parent.children) { if (owned.has(child)) visit(child); else list.push(child); } };
    visit(m.overlay);
    return list.map(el => ({ tag: el.tagName.toLowerCase(), class: String(el.getAttribute('class')), shown: el.getClientRects().length > 0 && !el.closest('[hidden], [aria-hidden="true"]'), text: String(el.innerText ?? el.textContent).slice(0, 200) }));
  }
  const shown = el => el.getClientRects().length > 0 && !el.closest('[hidden], [aria-hidden="true"]');

  window.fixture = {
    nativeClicks: 0,
    menuClicks: [],
    balanceSubmits: [],
    balanceStay: false,
    syncClicks: 0,
    sync(id, count = 1, lang = 'zh') { if (count > 0) synced.set(Number(id), { count, lang }); else synced.delete(Number(id)); render(); },
    decoy: false, // opens an unrelated dialog together with the next Use Key dialog
    route(next) { closeUseKeyModal(); kind = next; ids = firstRows(next); history.pushState({}, '', next === 'keys' ? '/keys' : '/admin/' + next); render(); },
    recycle(id) {
      const row = target.querySelector('tr[data-row-id]'); row.dataset.rowId = String(id); shownKey.set(row, Number(id));
      const column = [...row.closest('table').tHead.rows[0].cells].findIndex(cell => cell.textContent.trim() === 'ID'), cell = row.cells[column];
      if (cell.firstElementChild) cell.firstElementChild.textContent = `#${id}`; else cell.textContent = String(id);
    },
    render,
    mobileID(show) { showMobileID = show; render(); },
    rows(values) { ids = values; render(); },
    identity(value) { if (value) localStorage.setItem('auth_token', value); else localStorage.removeItem('auth_token'); document.getElementById('fixture-change').textContent = value || 'removed'; window.dispatchEvent(new StorageEvent('storage', { key: 'auth_token' })); },
    bind(id, group) { keyGroups.set(Number(id), group); render(); },
    show(label) { // Vue draws the tutorial again for another client, with no click on a tab
      const client = modal?.clients.find(item => item.label === label);
      if (client) { modal.client = client.id; modal.tab = 'unix'; renderModal(modal); }
    },
    openUseKey(id) { openUseKeyModal(keyOf(id), false); },
    snapshot() {
      if (!modal) return { open: false };
      const m = modal, live = name => m.slots.get(name)?.nodeType === 1 ? m.slots.get(name) : null;
      const tabs = name => { const nav = live(name)?.firstElementChild; return nav ? [...nav.querySelectorAll('button')].filter(button => owned.has(button)).map(button => ({ label: button.textContent.trim(), active: button.classList.contains('border-primary-500'), shown: shown(button) })) : []; };
      listening = false;
      try {
        return {
          open: true, viaClick: m.viaClick,
          // The official tabs and files, as Vue keeps them; what the Helper added is listed apart.
          clients: tabs('clients'), shells: tabs('shells'),
          files: live('blocks') ? [...live('blocks').children].filter(item => owned.has(item)).map(item => ({ path: item.querySelector('.font-mono').textContent, shown: shown(item.querySelector('code')) })) : [],
          regions: Object.fromEntries([...m.slots].map(([name, el]) => [name, { mounted: el.nodeType === 1, shown: el.nodeType === 1 && shown(el), inModal: m.overlay.contains(el) }])),
          foreign: foreign(m),
        };
      } finally { listening = true; }
    },
    keyReads() { return keyReads.slice(); },
  };
  document.getElementById('users').addEventListener('click', () => window.fixture.route('users'));
  document.getElementById('accounts').addEventListener('click', () => window.fixture.route('accounts'));
  document.getElementById('groups')?.addEventListener('click', () => window.fixture.route('groups'));
  document.getElementById('keys')?.addEventListener('click', () => window.fixture.route('keys'));
  document.getElementById('dark').addEventListener('click', () => document.documentElement.classList.toggle('dark'));
  localStorage.setItem('auth_token', 'fixture-admin-jwt');
  localStorage.setItem('auth_user', JSON.stringify({ role: 'admin' }));
  render();
})();
