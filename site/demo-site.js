/* GitHub Pages demo: a plain-DOM stand-in for the sub2api pages that the Helper enhances.
 *
 * Element order, roles and Chinese strings follow sub2api v0.2.27 (AppLayout.vue, AppSidebar.vue,
 * AppHeader.vue, TablePageLayout.vue, DataTable.vue, Pagination.vue, CustomPageView.vue, BaseDialog.vue
 * and UseKeyModal.vue; LGPL-3.0; see THIRD_PARTY_NOTICES.md and LICENSES/), and the icons carry the
 * geometry of its Icon.vue. demo.css holds the layout values the production stylesheet does not keep.
 * The Helper's own production script (native.js) finds these pages by the same structure it looks for
 * on a site, and adds its buttons and the guide tab to them as it does there.
 *
 * Nothing here is a key or a request. Rows come from demo-adapter.js; the official tutorial shows the
 * word YOUR_API_KEY where a site would show the member's key.
 */
'use strict';
(() => {
  const demo = window.helperDemo;
  if (!demo || !document.body.classList.contains('demo-site')) return;
  const { node, data, base, assetRoot, SITE } = demo;
  // With the repository path on GitHub Pages (/sub2api-helper/admin/groups/), as the address bar shows it.
  const pathOf = relative => new URL(relative, assetRoot).pathname;
  const DEPLOY = 'https://github.com/AaronYang0628/sub2api-helper/blob/main/docs/deployment.md';
  const HOME = 'admin/groups';
  const KEY = 'YOUR_API_KEY';
  const TEXT_NAME = 'font-medium text-gray-900 dark:text-white';

  // Icon.vue: one 24x24 stroked path with round caps, stroke 1.5. Sizes: xs .75rem, sm 1rem, md 1.25rem.
  const PATHS = {
    "grid": "M3.75 6A2.25 2.25 0 016 3.75h2.25A2.25 2.25 0 0110.5 6v2.25a2.25 2.25 0 01-2.25 2.25H6a2.25 2.25 0 01-2.25-2.25V6zM3.75 15.75A2.25 2.25 0 016 13.5h2.25a2.25 2.25 0 012.25 2.25V18a2.25 2.25 0 01-2.25 2.25H6A2.25 2.25 0 013.75 18v-2.25zM13.5 6a2.25 2.25 0 012.25-2.25H18A2.25 2.25 0 0120.25 6v2.25A2.25 2.25 0 0118 10.5h-2.25a2.25 2.25 0 01-2.25-2.25V6zM13.5 15.75a2.25 2.25 0 012.25-2.25H18a2.25 2.25 0 012.25 2.25V18A2.25 2.25 0 0118 20.25h-2.25A2.25 2.25 0 0113.5 18v-2.25z",
    "users": "M17 20h5v-2a3 3 0 00-5.356-1.857M17 20H7m10 0v-2c0-.656-.126-1.283-.356-1.857M7 20H2v-2a3 3 0 015.356-1.857M7 20v-2c0-.656.126-1.283.356-1.857m0 0a5.002 5.002 0 019.288 0M15 7a3 3 0 11-6 0 3 3 0 016 0zm6 3a2 2 0 11-4 0 2 2 0 014 0zM7 10a2 2 0 11-4 0 2 2 0 014 0z",
    "cog": "M9.594 3.94c.09-.542.56-.94 1.11-.94h2.593c.55 0 1.02.398 1.11.94l.213 1.281c.063.374.313.686.645.87.074.04.147.083.22.127.324.196.72.257 1.075.124l1.217-.456a1.125 1.125 0 011.37.49l1.296 2.247a1.125 1.125 0 01-.26 1.431l-1.003.827c-.293.24-.438.613-.431.992a6.759 6.759 0 010 .255c-.007.378.138.75.43.99l1.005.828c.424.35.534.954.26 1.43l-1.298 2.247a1.125 1.125 0 01-1.369.491l-1.217-.456c-.355-.133-.75-.072-1.076.124a6.57 6.57 0 01-.22.128c-.331.183-.581.495-.644.869l-.213 1.28c-.09.543-.56.941-1.11.941h-2.594c-.55 0-1.02-.398-1.11-.94l-.213-1.281c-.062-.374-.312-.686-.644-.87a6.52 6.52 0 01-.22-.127c-.325-.196-.72-.257-1.076-.124l-1.217.456a1.125 1.125 0 01-1.369-.49l-1.297-2.247a1.125 1.125 0 01.26-1.431l1.004-.827c.292-.24.437-.613.43-.992a6.932 6.932 0 010-.255c.007-.378-.138-.75-.43-.99l-1.004-.828a1.125 1.125 0 01-.26-1.43l1.297-2.247a1.125 1.125 0 011.37-.491l1.216.456c.356.133.751.072 1.076-.124.072-.044.146-.087.22-.128.332-.183.582-.495.644-.869l.214-1.281z M15 12a3 3 0 11-6 0 3 3 0 016 0z",
    "gift": "M21 11.25v8.25a1.5 1.5 0 01-1.5 1.5H5.25a1.5 1.5 0 01-1.5-1.5v-8.25M12 4.875A2.625 2.625 0 109.375 7.5H12m0-2.625V7.5m0-2.625A2.625 2.625 0 1114.625 7.5H12m0 0V21m-8.625-9.75h18c.621 0 1.125-.504 1.125-1.125v-1.5c0-.621-.504-1.125-1.125-1.125h-18c-.621 0-1.125.504-1.125 1.125v1.5c0 .621.504 1.125 1.125 1.125z",
    "checkCircle": "M9 12.75L11.25 15 15 9.75M21 12a9 9 0 11-18 0 9 9 0 0118 0z",
    "edit": "M16.862 4.487l1.687-1.688a1.875 1.875 0 112.652 2.652L10.582 16.07a4.5 4.5 0 01-1.897 1.13L6 18l.8-2.685a4.5 4.5 0 011.13-1.897l8.932-8.931zm0 0L19.5 7.125M18 14v4.75A2.25 2.25 0 0115.75 21H5.25A2.25 2.25 0 013 18.75V8.25A2.25 2.25 0 015.25 6H10",
    "trash": "M14.74 9l-.346 9m-4.788 0L9.26 9m9.968-3.21c.342.052.682.107 1.022.166m-1.022-.165L18.16 19.673a2.25 2.25 0 01-2.244 2.077H8.084a2.25 2.25 0 01-2.244-2.077L4.772 5.79m14.456 0a48.108 48.108 0 00-3.478-.397m-12 .562c.34-.059.68-.114 1.022-.165m0 0a48.11 48.11 0 013.478-.397m7.5 0v-.916c0-1.18-.91-2.164-2.09-2.201a51.964 51.964 0 00-3.32 0c-1.18.037-2.09 1.022-2.09 2.201v.916m7.5 0a48.667 48.667 0 00-7.5 0",
    "clipboard": "M9 5H7a2 2 0 00-2 2v12a2 2 0 002 2h10a2 2 0 002-2V7a2 2 0 00-2-2h-2M9 5a2 2 0 002 2h2a2 2 0 002-2M9 5a2 2 0 012-2h2a2 2 0 012 2",
    "x": "M6 18L18 6M6 6l12 12",
    "infoCircle": "M11.25 11.25l.041-.02a.75.75 0 011.063.852l-.708 2.836a.75.75 0 001.063.853l.041-.021M21 12a9 9 0 11-18 0 9 9 0 0118 0zm-9-3.75h.008v.008H12V8.25z",
    "exclamationCircle": "M12 9v3.75m9-.75a9 9 0 11-18 0 9 9 0 0118 0zm-9 3.75h.008v.008H12v-.008z",
    "chevronRight": "M8.25 4.5l7.5 7.5-7.5 7.5",
    "plus": "M12 4.5v15m7.5-7.5h-15",
    "search": "M21 21l-5.197-5.197m0 0A7.5 7.5 0 105.196 5.196a7.5 7.5 0 0010.607 10.607z",
    "chart": "M3 13.125C3 12.504 3.504 12 4.125 12h2.25c.621 0 1.125.504 1.125 1.125v6.75C7.5 20.496 6.996 21 6.375 21h-2.25A1.125 1.125 0 013 19.875v-6.75zM9.75 8.625c0-.621.504-1.125 1.125-1.125h2.25c.621 0 1.125.504 1.125 1.125v11.25c0 .621-.504 1.125-1.125 1.125h-2.25a1.125 1.125 0 01-1.125-1.125V8.625zM16.5 4.125c0-.621.504-1.125 1.125-1.125h2.25C20.496 3 21 3.504 21 4.125v15.75c0 .621-.504 1.125-1.125 1.125h-2.25a1.125 1.125 0 01-1.125-1.125V4.125z",
    "key": "M15.75 5.25a3 3 0 013 3m3 0a6 6 0 01-7.029 5.912c-.563-.097-1.159.026-1.563.43L10.5 17.25H8.25v2.25H6v2.25H2.25v-2.818c0-.597.237-1.17.659-1.591l6.499-6.499c.404-.404.527-1 .43-1.563A6 6 0 1121.75 8.25z",
    "user": "M15.75 6a3.75 3.75 0 11-7.5 0 3.75 3.75 0 017.5 0zM4.501 20.118a7.5 7.5 0 0114.998 0A17.933 17.933 0 0112 21.75c-2.676 0-5.216-.584-7.499-1.632z",
    "globe": "M12 21a9.004 9.004 0 008.716-6.747M12 21a9.004 9.004 0 01-8.716-6.747M12 21c2.485 0 4.5-4.03 4.5-9S14.485 3 12 3m0 18c-2.485 0-4.5-4.03-4.5-9S9.515 3 12 3m0 0a8.997 8.997 0 017.843 4.582M12 3a8.997 8.997 0 00-7.843 4.582m15.686 0A11.953 11.953 0 0112 10.5c-2.998 0-5.74-1.1-7.843-2.918m15.686 0A8.959 8.959 0 0121 12c0 .778-.099 1.533-.284 2.253m0 0A17.919 17.919 0 0112 16.5c-3.162 0-6.133-.815-8.716-2.247m0 0A9.015 9.015 0 013 12c0-1.605.42-3.113 1.157-4.418",
    "menu": "M3.75 6.75h16.5M3.75 12h16.5m-16.5 5.25h16.5",
    "sun": "M12 3v2.25m6.364.386l-1.591 1.591M21 12h-2.25m-.386 6.364l-1.591-1.591M12 18.75V21m-4.773-4.227l-1.591 1.591M5.25 12H3m4.227-4.773L5.636 5.636M15.75 12a3.75 3.75 0 11-7.5 0 3.75 3.75 0 017.5 0z",
    "moon": "M21.752 15.002A9.718 9.718 0 0118 15.75c-5.385 0-9.75-4.365-9.75-9.75 0-1.33.266-2.597.748-3.752A9.753 9.753 0 003 11.25C3 16.635 7.365 21 12.75 21a9.753 9.753 0 009.002-5.998z",
    "chevronDown": "M19.5 8.25l-7.5 7.5-7.5-7.5",
    "chevronLeft": "M15.75 19.5L8.25 12l7.5-7.5",
    "terminal": "M6.75 7.5l3 2.25-3 2.25m4.5 0h3m-9 8.25h13.5A2.25 2.25 0 0021 18V6a2.25 2.25 0 00-2.25-2.25H5.25A2.25 2.25 0 003 6v12a2.25 2.25 0 002.25 2.25z",
    "upload": "M3 16.5v2.25A2.25 2.25 0 005.25 21h13.5A2.25 2.25 0 0021 18.75V16.5m-13.5-9L12 3m0 0l4.5 4.5M12 3v13.5",
    "ban": "M18.364 18.364A9 9 0 005.636 5.636m12.728 12.728A9 9 0 015.636 5.636m12.728 12.728L5.636 5.636",
    "copy": "M8 16H6a2 2 0 01-2-2V6a2 2 0 012-2h8a2 2 0 012 2v2m-6 12h8a2 2 0 002-2v-8a2 2 0 00-2-2h-8a2 2 0 00-2 2v8a2 2 0 002 2z",
    "dollar": "M12 6v12m-3-2.818l.879.659c1.171.879 3.07.879 4.242 0 1.172-.879 1.172-2.303 0-3.182C13.536 12.219 12.768 12 12 12c-.725 0-1.45-.22-2.003-.659-1.106-.879-1.106-2.303 0-3.182s2.9-.879 4.006 0l.415.33M21 12a9 9 0 11-18 0 9 9 0 0118 0z",
    "bolt": "M13 10V3L4 14h7v7l9-11h-7z",
    "check": "M4.5 12.75l6 6 9-13.5",
    "book": "M12 6.042A8.967 8.967 0 006 3.75c-1.052 0-2.062.18-3 .512v14.25A8.987 8.987 0 016 18c2.305 0 4.408.867 6 2.292m0-14.25a8.966 8.966 0 016-2.292c1.052 0 2.062.18 3 .512v14.25A8.987 8.987 0 0018 18a8.967 8.967 0 00-6 2.292m0-14.25v14.25",
    "more": "M6.75 12a.75.75 0 11-1.5 0 .75.75 0 011.5 0zM12.75 12a.75.75 0 11-1.5 0 .75.75 0 011.5 0zM18.75 12a.75.75 0 11-1.5 0 .75.75 0 011.5 0z",
    "apple": "M18.71 19.5c-.83 1.24-1.71 2.45-3.05 2.47-1.34.03-1.77-.79-3.29-.79-1.53 0-2 .77-3.27.82-1.31.05-2.3-1.32-3.14-2.53C4.25 17 2.94 12.45 4.7 9.39c.87-1.52 2.43-2.48 4.12-2.51 1.28-.02 2.5.87 3.29.87.78 0 2.26-1.07 3.81-.91.65.03 2.47.26 3.64 1.98-.09.06-2.17 1.28-2.15 3.81.03 3.02 2.65 4.03 2.68 4.04-.03.07-.42 1.44-1.38 2.83M13 3.5c.73-.83 1.94-1.46 2.94-1.5.13 1.17-.34 2.35-1.04 3.19-.69.85-1.83 1.51-2.95 1.42-.15-1.15.41-2.35 1.05-3.11z",
    "windows": "M3 12V6.75l6-1.32v6.48L3 12zm17-9v8.75l-10 .15V5.21L20 3zM3 13l6 .09v6.81l-6-1.15V13zm7 .25l10 .15V21l-10-1.91v-5.84z",
    "sparkle": "M9.813 15.904 9 18.75l-.813-2.846a4.5 4.5 0 0 0-3.09-3.09L2.25 12l2.846-.813a4.5 4.5 0 0 0 3.09-3.09L9 5.25l.813 2.846a4.5 4.5 0 0 0 3.09 3.09L15.75 12l-2.846.813a4.5 4.5 0 0 0-3.09 3.09ZM18.259 8.715 18 9.75l-.259-1.035a3.375 3.375 0 0 0-2.455-2.456L14.25 6l1.036-.259a3.375 3.375 0 0 0 2.455-2.456L18 2.25l.259 1.035a3.375 3.375 0 0 0 2.456 2.456L21.75 6l-1.035.259a3.375 3.375 0 0 0-2.456 2.456ZM16.894 20.567 16.5 21.75l-.394-1.183a2.25 2.25 0 0 0-1.423-1.423L13.5 18.75l1.183-.394a2.25 2.25 0 0 0 1.423-1.423l.394-1.183.394 1.183a2.25 2.25 0 0 0 1.423 1.423l1.183.394-1.183.394a2.25 2.25 0 0 0-1.423 1.423Z",
    "folder": "M2.25 12.75V12A2.25 2.25 0 014.5 9.75h15A2.25 2.25 0 0121.75 12v.75m-8.69-6.44l-2.12-2.12a1.5 1.5 0 00-1.061-.44H4.5A2.25 2.25 0 002.25 6v12a2.25 2.25 0 002.25 2.25h15A2.25 2.25 0 0021.75 18V9a2.25 2.25 0 00-2.25-2.25h-5.379a1.5 1.5 0 01-1.06-.44z",
    "warning": "M12 9v3.75m-9.303 3.376c-.866 1.5.217 3.374 1.948 3.374h14.71c1.73 0 2.813-1.874 1.948-3.374L13.949 3.378c-.866-1.5-3.032-1.5-3.898 0L2.697 16.126zM12 15.75h.007v.008H12v-.008z",
    "wallet": "M2.25 18.75a60.07 60.07 0 0115.797 2.101c.727.198 1.453-.342 1.453-1.096V18.75M3.75 4.5v.75A.75.75 0 013 6h-.75m0 0v-.375c0-.621.504-1.125 1.125-1.125H20.25M2.25 6v9m18-10.5v.75c0 .414.336.75.75.75h.75m-1.5-1.5h.375c.621 0 1.125.504 1.125 1.125v9.75c0 .621-.504 1.125-1.125 1.125h-.375m1.5-1.5H21a.75.75 0 00-.75.75v.75m0 0H3.75m0 0h-.375a1.125 1.125 0 01-1.125-1.125V15m1.5 1.5v-.75A.75.75 0 003 15h-.75M15 10.5a3 3 0 11-6 0 3 3 0 016 0zm3 0h.008v.008H18V10.5zm-12 0h.008v.008H6V10.5z",
    "inbox": "M20 13V6a2 2 0 00-2-2H6a2 2 0 00-2 2v7m16 0v5a2 2 0 01-2 2H6a2 2 0 01-2-2v-5m16 0h-2.586a1 1 0 00-.707.293l-2.414 2.414a1 1 0 01-.707.293h-3.172a1 1 0 01-.707-.293l-2.414-2.414A1 1 0 006.586 13H4",
    "refresh": "M16.023 9.348h4.992v-.001M2.985 19.644v-4.992m0 0h4.992m-4.993 0l3.181 3.183a8.25 8.25 0 0013.803-3.7M4.031 9.865a8.25 8.25 0 0113.803-3.7l3.181 3.182m0-4.991v4.99",
  };
  function icon(name, size = 'md') {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    for (const [key, value] of Object.entries({ viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', 'stroke-width': '1.5', 'aria-hidden': 'true', class: `ds-icon ds-icon-${size}` })) svg.setAttribute(key, value);
    const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    for (const [key, value] of Object.entries({ 'stroke-linecap': 'round', 'stroke-linejoin': 'round', d: PATHS[name] })) path.setAttribute(key, value);
    svg.append(path); return svg;
  }

  // ---- Pages --------------------------------------------------------------------------------------
  const NAV = {
    admin: [
      ['admin/dashboard', '仪表盘', 'grid'], ['admin/ops', '运维监控', 'chart'], ['admin/users', '用户管理', 'users'],
      ['admin/groups', '分组管理', 'folder'], ['admin/accounts', '账号管理', 'globe'], ['admin/settings', '系统设置', 'cog'],
    ],
    // The last entries are the Helper's items in the custom menu, each with its own green icon.
    personal: [['keys', 'API 密钥', 'key'], ['usage', '使用记录', 'chart'], ['redeem', '兑换', 'gift'], ['profile', '个人资料', 'user'],
      ['custom/guide', '使用前必读', 'guide'], ['custom/catalog', '可用模型', 'catalog'], ['custom/pricing', '模型价格统计', 'pricing'], ['custom/benchmark', '智商检测', 'benchmark']],
  };
  const PAGES = {
    'admin/accounts': { title: '账号管理', description: '管理 AI 平台账号和 Cookie', draw: drawAccounts,
      note: '账号行末的「定时」由 Helper 添加：设置运行时段，只改动本页的示例数据。有有效时段的账号，名称旁多一个闹钟，悬停可看时段。' },
    'admin/users': { title: '用户管理', description: '管理用户账户和权限', draw: drawUsers,
      note: '用户行末的「邮件」由 Helper 添加。打开「更多」可以模拟充值：示例用户 B 今日总消耗 $2.35（钱包 $0.35、订阅 $2.00），高于余额时标绿，充值到不低于总消耗后绿色退去；示例用户 C 只用了订阅，也会标绿，同时带着提醒标记，在「更多」里清除余额标记后，黄色的提醒颜色会重新露出来。' },
    'admin/groups': { title: '分组管理', description: '管理 API 密钥分组和费率配置', draw: drawGroups,
      note: '分组行末的「编辑接入指南」由 Helper 添加：保存后到「API 密钥」点「使用密钥」，就能在原站弹窗里看到它。' },
    'keys': { title: 'API 密钥', description: '管理您的 API 密钥和访问令牌', draw: drawKeys,
      note: '「使用密钥」打开的是原站弹窗；其中带虚线框的「接入指南」来自该密钥所属的分组，由 Helper 加进去，代码里的占位符会就地换成该密钥的演示值。' },
    'custom/guide': { title: '使用前必读', description: '', draw: () => embed('guide'),
      note: '这里展示内置图文，截图使用示例数据。试试从「查找可用模型」进入模型页。' },
    'custom/catalog': { title: '可用模型', description: '', draw: () => embed('catalog'),
      note: '悬停或触摸今日性能的短柱可查看延迟。复制模型名后，可在「API 密钥 → 团队共用 → 使用密钥」查看配置。所有数据均为示例。' },
    'custom/pricing': { title: '模型价格统计', description: '', draw: () => embed('pricing'),
      note: '这一页由 Helper 提供，嵌在原站页面里；分组、用量和价格都是示例。' },
    'custom/benchmark': { title: '智商检测', description: '', draw: () => embed('benchmark'),
      note: '这一页由 Helper 提供，嵌在原站页面里；作品是离线示例，不调用模型。' },
  };
  // gallery.html was the address of the gallery in the first versions of the demo: an old link still opens it.
  const ALIAS = { 'gallery.html': 'custom/benchmark' };
  function current() {
    const path = location.pathname;
    const relative = (path.startsWith(base) ? path.slice(base.length) : path).replace(/index\.html$/, '').replace(/^\/+|\/+$/g, '');
    const route = ALIAS[relative] || relative;
    return PAGES[route] ? route : HOME;
  }

  let toastTimer = 0;
  function notify(text) {
    document.querySelector('.ds-toast')?.remove();
    clearTimeout(toastTimer);
    const toast = node('div', { class: 'toast ds-toast', role: 'status' }, node('p', { class: 'ds-toast-text' }, text));
    document.body.append(toast);
    toastTimer = setTimeout(() => toast.remove(), 3200);
  }
  const original = () => notify('这是 sub2api 原有的操作，演示里没有模拟');
  const absent = () => notify('演示站只包含分组管理、账号管理、用户管理、API 密钥和四个 Helper 页面');

  // ---- Shell: side panel, header, content -------------------------------------------------------------
  function navItem([route, label, glyph]) {
    const custom = route.startsWith('custom/');
    const content = [custom ? node('span', { class: 'ds-svg-icon' }, node('img', { src: new URL(`assets/feature-icons/${glyph}.svg`, assetRoot).href, alt: '' })) : icon(glyph),
      node('span', { class: 'ds-label' }, label)];
    return PAGES[route]
      ? node('a', { class: 'ds-link', 'data-route': route, href: pathOf(route + '/') }, ...content)
      : node('span', { class: 'ds-link is-inert', 'data-route': route, title: '演示站未包含这个页面', onclick: absent }, ...content);
  }
  const navPane = node('aside', { class: 'ds-sidebar', 'aria-label': '站点导航' },
    node('div', { class: 'ds-sidebar-header' },
      node('a', { class: 'ds-logo', href: pathOf(HOME + '/'), 'aria-label': 'Sub2API' }, 'S'),
      node('div', { class: 'ds-brand' }, node('a', { class: 'ds-brand-title', href: pathOf(HOME + '/') }, 'Sub2API'), node('span', { class: 'badge badge-gray' }, '演示'))),
    node('nav', { class: 'ds-nav', 'aria-label': '主导航' },
      node('div', { class: 'ds-section' }, NAV.admin.map(navItem)),
      node('div', { class: 'ds-section' }, node('div', { class: 'ds-section-title' }, '我的账户'), NAV.personal.map(navItem))),
    node('div', { class: 'ds-sidebar-foot' },
      node('button', { type: 'button', class: 'ds-link', id: 'demo-theme', onclick: () => demo.setTheme(!demo.isDark()) },
        icon(demo.isDark() ? 'sun' : 'moon'), node('span', { class: 'ds-label' }, demo.isDark() ? '浅色模式' : '深色模式')),
      node('button', { type: 'button', class: 'ds-link', id: 'demo-reset', onclick: () => location.reload() }, icon('refresh'), node('span', { class: 'ds-label' }, '重置演示'))));
  const me = data.users.find(user => user.role === 'admin');
  const pageTitle = node('h1', { class: 'ds-title' }), pageDescription = node('p', { class: 'ds-description' });
  const scrim = node('div', { class: 'ds-scrim', onclick: closeSidebar });
  const menuButton = node('button', { type: 'button', class: 'btn btn-ghost btn-icon ds-menu-button', 'aria-label': '切换菜单', 'aria-expanded': 'false', onclick: () => {
    const open = !navPane.classList.contains('is-open');
    navPane.classList.toggle('is-open', open); scrim.classList.toggle('is-open', open); menuButton.setAttribute('aria-expanded', String(open));
  } }, icon('menu'));
  function closeSidebar() { navPane.classList.remove('is-open'); scrim.classList.remove('is-open'); menuButton.setAttribute('aria-expanded', 'false'); }
  const main = node('main', { class: 'ds-content', id: 'demo-main', tabindex: '-1' });
  document.getElementById('demo-app').append(node('div', { class: 'ds-layout' },
    node('div', { class: 'ds-mesh', 'aria-hidden': 'true' }), navPane, scrim,
    node('div', { class: 'ds-main' },
      node('header', { class: 'ds-header' }, node('div', { class: 'ds-header-bar' },
        node('div', { class: 'ds-header-left' }, menuButton, node('div', {}, pageTitle, pageDescription)),
        node('div', { class: 'ds-header-right' },
          node('a', { class: 'ds-docs', href: DEPLOY, target: '_blank', rel: 'noopener noreferrer' }, icon('book', 'sm'), '部署说明'),
          node('div', { class: 'ds-balance', title: '可用余额（示例）' }, icon('wallet'), node('strong', {}, '$128.50')),
          node('div', { class: 'ds-user', 'aria-label': `已登录：${me.username}` },
            node('span', { class: 'ds-avatar', 'aria-hidden': 'true' }, me.username.slice(0, 2)),
            node('div', { class: 'ds-user-text' }, node('div', { class: 'ds-user-name' }, me.username), node('div', { class: 'ds-user-role' }, '管理员')))))),
      main)));

  function render() {
    const route = current(), page = PAGES[route];
    closeSidebar();
    for (const item of navPane.querySelectorAll('[data-route]')) {
      const active = item.dataset.route === route;
      item.classList.toggle('is-active', active);
      if (active) item.setAttribute('aria-current', 'page'); else item.removeAttribute('aria-current');
    }
    pageTitle.textContent = page.title;
    pageDescription.textContent = page.description; pageDescription.hidden = !page.description;
    document.title = `${page.title} - Sub2API 演示`;
    main.replaceChildren(node('p', { class: 'ds-note-bar' }, node('span', { class: 'badge badge-gray' }, '静态演示'), page.note), page.draw());
  }
  function go(route) {
    history.pushState({ route }, '', pathOf(route + '/'));
    render();
  }
  navPane.addEventListener('click', event => {
    const item = event.target.closest('a[data-route]'); // the entries without a page are not links
    if (!item || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault(); go(item.dataset.route);
  });
  window.addEventListener('popstate', render);
  demo.listen(kind => {
    if (kind === 'theme') {
      // An embedded page takes the theme from its address, as sub2api hands it over.
      themeLabel();
      if (current().startsWith('custom/')) render();
    } else refreshStatuses();
  });

  // ---- Lists (TablePageLayout.vue, DataTable.vue, Pagination.vue) ---------------------------------
  const ROW_BUTTON = 'flex flex-col items-center gap-0.5 rounded-lg p-1.5 text-gray-500 transition-colors hover:bg-gray-100 hover:text-primary-600 dark:hover:bg-dark-700 dark:hover:text-primary-400';
  const CELL = 'whitespace-nowrap px-5 py-4 text-sm text-gray-900 dark:text-gray-100';
  // The row actions of the site itself. Without a handler a click only says that it is not simulated.
  function act(label, glyph, variant = '', options = {}) {
    return node('button', { type: 'button', class: `${ROW_BUTTON} ds-act ${variant}`, ...(options.attributes || {}), onclick: options.onclick || original },
      icon(glyph, 'sm'), node('span', { class: 'text-xs' }, label));
  }
  const groupOf = id => data.groups.find(group => group.id === id);
  const PLATFORM = { openai: 'OpenAI', anthropic: 'Anthropic', gemini: 'Gemini', kimi: 'Kimi', zhipu: 'Zhipu GLM', deepseek: 'DeepSeek', minimax: 'MiniMax' };
  const BADGE = { success: 'badge badge-success', gray: 'badge badge-gray', purple: 'badge badge-purple', primary: 'badge badge-primary' };
  const badge = (kind, text, extra) => node('span', { class: BADGE[kind], ...extra }, text);

  // #cell-name of AccountsView.vue: the name and, for an API-key account only, the site's own button
  // that syncs the upstream group name and notes; the sign-in address under them. The Helper puts its
  // clock for an enabled schedule right after that button, and looks for it by these very words.
  const SYNC = '同步并保存上游分组名称与备注';
  function drawAccounts() {
    return listPage({
      placeholder: '搜索账号...', action: '添加账号', search: account => `${account.name} demo-account-${account.id}`, rows: () => data.accounts, pin: [1],
      columns: [
        ['ID', account => '#' + account.id],
        ['账号名称', account => node('div', { class: 'ds-cell-main' },
          node('div', { class: 'flex items-center gap-1' }, node('span', { class: TEXT_NAME }, account.name),
            account.type === 'apikey' ? node('button', { type: 'button', class: 'inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-lg text-primary-600 hover:bg-gray-100 dark:text-primary-400 dark:hover:bg-dark-700', title: SYNC, 'aria-label': SYNC, onclick: original }, icon('refresh', 'xs')) : null),
          node('span', { class: 'ds-cell-sub' }, `demo-account-${account.id}@example.invalid`))],
        ['平台 / 类型', account => node('span', { class: `ds-pill ds-pill-${account.platform}` }, `${account.platform} / ${account.type === 'apikey' ? 'API Key' : 'OAuth'}`)],
        ['分组', account => groupOf(account.group_ids[0])?.name || '未分配分组'],
        ['调度状态', account => badge(account.schedulable ? 'success' : 'gray', account.schedulable ? '可调度' : '暂停调度', { 'data-demo-account-status': account.id })],
        ['操作', () => node('div', { class: 'flex items-center gap-1' }, act('编辑', 'edit'), act('删除', 'trash', 'is-danger'), act('更多', 'more', 'is-more'))],
      ],
    });
  }
  // formatBalance() of the site: full precision without trailing zeros, at least two decimals.
  function fmtBalance(value) {
    if (!value) return '0.00';
    const formatted = value.toFixed(8).replace(/\.?0+$/, '');
    const parts = formatted.split('.');
    if (parts.length === 1) return formatted + '.00';
    if (parts[1].length === 1) return formatted + '0';
    return formatted;
  }
  // ---- The More menu of a user row and the official balance form (UsersView.vue, UserBalanceModal.vue) --
  const MENU_ITEM = 'flex w-full items-center gap-2 px-4 py-2 text-sm text-gray-700 hover:bg-gray-100 dark:text-gray-300 dark:hover:bg-dark-700';
  const MENU_DANGER = 'flex w-full items-center gap-2 px-4 py-2 text-sm text-red-600 hover:bg-red-50 dark:text-red-400 dark:hover:bg-red-900/20';
  let userMenu = null;
  function closeUserMenu() { userMenu?.remove(); userMenu = null; }
  document.addEventListener('click', event => { if (userMenu && !userMenu.contains(event.target)) closeUserMenu(); });
  document.addEventListener('keydown', event => { if (event.key === 'Escape') { closeUserMenu(); closeBalanceDialog(); } });
  function openUserMenu(user, button) {
    if (userMenu?.dataset.user === String(user.id)) { closeUserMenu(); return; }
    closeUserMenu();
    // No .stop here: the click reaches the document, as it does upstream, and that is how the bridge
    // learns which user the balance form belongs to.
    const item = (label, glyph, cls = MENU_ITEM, onclick = original) => {
      const entry = node('button', { type: 'button', class: cls, onclick: () => { closeUserMenu(); onclick(); } }, icon(glyph, 'sm'), label);
      return entry;
    };
    const divider = () => node('div', { class: 'my-1 border-t border-gray-100 dark:border-dark-700' });
    const entries = [item('API密钥', 'key'), item('分组', 'users'), divider(), item('充值', 'plus', MENU_ITEM, () => openBalanceModal(user)), item('退款', 'ban'), item('平台限额', 'chart'), item('充值记录', 'dollar'), divider()];
    if (user.role !== 'admin') entries.push(item('删除', 'trash', MENU_DANGER));
    // Teleported next to the trigger, as the upstream menu is: the bridge recognizes this shape.
    const list = node('div', { class: 'py-1' }, entries);
    userMenu = node('div', { class: 'ds-menu', 'data-user': user.id }, list);
    document.body.append(userMenu);
    const rect = button.getBoundingClientRect();
    const width = userMenu.offsetWidth, height = userMenu.offsetHeight;
    userMenu.style.top = Math.max(8, Math.min(rect.bottom + 4, window.innerHeight - height - 8)) + 'px';
    userMenu.style.left = Math.max(8, Math.min(rect.right - width, window.innerWidth - width - 8)) + 'px';
  }
  // The official recharge dialog: its form#balance-form is what the bridge watches. Only the submit is
  // real here; the amount lands in the page's memory and the list's own refresh takes it from there.
  let balanceDialog = null;
  function closeBalanceDialog() { balanceDialog?.remove(); balanceDialog = null; }
  function openBalanceModal(user) {
    closeBalanceDialog();
    const amount = node('input', { type: 'number', class: 'input pl-8', min: '0', step: 'any', required: true, 'aria-label': '充值金额' });
    const preview = node('span', { class: 'font-bold text-gray-900 dark:text-gray-100' }, '$' + fmtBalance(user.balance));
    amount.addEventListener('input', () => {
      const next = user.balance + (Number(amount.value) || 0);
      preview.textContent = '$' + fmtBalance(Math.abs(next) < 1e-10 ? 0 : next);
    });
    const form = node('form', { id: 'balance-form', class: 'space-y-5' },
      node('div', { class: 'flex items-center gap-3 rounded-xl bg-gray-50 p-4 dark:bg-dark-700' },
        node('div', { class: 'flex h-10 w-10 items-center justify-center rounded-full bg-primary-100' }, node('span', { class: 'text-lg font-medium text-primary-700' }, user.email.charAt(0).toUpperCase())),
        node('div', { class: 'flex-1' }, node('p', { class: 'font-medium text-gray-900 dark:text-gray-100' }, user.email),
          node('p', { class: 'text-sm text-gray-500 dark:text-gray-400' }, `当前余额: $${fmtBalance(user.balance)}`))),
      node('div', {}, node('label', { class: 'input-label' }, '充值金额'),
        node('div', { class: 'relative flex-1' }, node('div', { class: 'absolute left-3 top-1/2 -translate-y-1/2 font-medium text-gray-500' }, '$'), amount)),
      node('div', { class: 'rounded-xl border border-blue-200 bg-blue-50 p-4 dark:border-blue-800 dark:bg-blue-950' },
        node('div', { class: 'flex items-center justify-between text-sm' }, node('span', { class: 'text-gray-700 dark:text-gray-300' }, '新余额:'), preview)));
    form.addEventListener('submit', event => {
      event.preventDefault();
      const value = Number(amount.value);
      if (!Number.isFinite(value) || value <= 0) { notify('请输入有效的充值金额'); return; }
      if (demo.deposit(user.id, value)) notify(`已为 ${user.username} 充值 $${fmtBalance(value)}（示例）`);
      closeBalanceDialog();
    });
    const id = `balance-title-${++dialogCounter}`;
    const overlay = node('div', { class: 'modal-overlay ds-overlay', role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': id });
    overlay.append(node('div', { class: 'modal-content ds-balance-panel' },
      node('div', { class: 'modal-header' }, node('h3', { id, class: 'modal-title' }, '充值'),
        node('button', { type: 'button', class: 'ds-close', 'aria-label': 'Close modal', onclick: closeBalanceDialog }, icon('x'))),
      node('div', { class: 'modal-body' }, form),
      node('div', { class: 'modal-footer' }, node('div', { class: 'flex justify-end gap-3' },
        node('button', { type: 'button', class: 'btn btn-secondary', onclick: closeBalanceDialog }, '取消'),
        node('button', { type: 'submit', form: 'balance-form', class: 'btn bg-emerald-600 text-white' }, '确认')))));
    balanceDialog = overlay;
    document.body.append(overlay);
    overlay.classList.add('is-enter');
    requestAnimationFrame(() => requestAnimationFrame(() => overlay.classList.remove('is-enter')));
    setTimeout(() => amount.focus(), 0);
  }
  function drawUsers() {
    return listPage({
      placeholder: '搜索用户...', action: '创建用户', search: user => `${user.email} ${user.username}`, rows: () => data.users, pin: [1],
      columns: [
        ['ID', user => '#' + user.id],
        ['邮箱', user => node('span', { class: TEXT_NAME }, user.email)],
        ['用户名', user => user.username],
        ['角色', user => badge(user.role === 'admin' ? 'purple' : 'gray', user.role === 'admin' ? '管理员' : '用户')],
        ['余额', user => node('span', { class: 'ds-balance-cell', 'data-demo-balance': user.id }, '$' + fmtBalance(user.balance))],
        ['状态', user => badge(user.status === 'active' ? 'success' : 'gray', user.status === 'active' ? '启用' : '禁用')],
        ['操作', user => node('div', { class: 'flex items-center gap-1' }, act('编辑', 'edit'),
          user.role === 'admin' ? null : act(user.status === 'active' ? '禁用' : '启用', user.status === 'active' ? 'ban' : 'checkCircle'),
          act('更多', 'more', 'is-more', { onclick: event => { event.stopPropagation(); openUserMenu(user, event.currentTarget); } }))],
      ],
    });
  }
  function drawGroups() {
    const count = (text, value, unit) => node('div', {}, text, node('strong', {}, String(value)), node('span', { class: 'ds-accounts-unit' }, unit));
    return listPage({
      placeholder: '搜索分组...', action: '创建分组', search: group => group.name, rows: () => data.groups, pin: [0],
      columns: [
        ['名称', group => node('span', { class: TEXT_NAME }, group.name)],
        ['平台', group => node('span', { class: `ds-pill ds-pill-${group.platform}` }, PLATFORM[group.platform] || group.platform)],
        ['类型', group => node('span', { class: `ds-type${group.subscription_type === 'subscription' ? ' is-subscription' : ''}` }, group.subscription_type === 'subscription' ? '订阅' : '标准')],
        ['倍率', group => node('span', { class: 'text-sm text-gray-700 dark:text-gray-300' }, `${group.rate_multiplier}x`)],
        ['专属', group => badge(group.is_exclusive ? 'primary' : 'gray', group.is_exclusive ? '专属' : '公开')],
        ['账号', group => node('div', { class: 'ds-accounts' }, count('可用:', group.active_account_count, '个账号'), count('总量:', group.account_count, '个账号'))],
        ['状态', () => badge('success', '启用')],
        // The Helper places its button after these; the native button marked below is what it anchors to.
        ['操作', () => node('div', { class: 'flex items-center gap-1' }, act('编辑', 'edit'), act('复制', 'copy', 'is-copy', { attributes: { 'data-testid': 'group-duplicate' } }),
          act('专属倍率', 'dollar', 'is-purple', { attributes: { 'data-testid': 'group-rate-multipliers' } }),
          act('专属 RPM', 'bolt', 'is-orange', { attributes: { 'data-testid': 'group-rpm-overrides' } }), act('删除', 'trash', 'is-danger'))],
      ],
    });
  }
  function drawKeys() {
    return listPage({
      placeholder: '搜索名称或Key...', action: '创建密钥', search: key => key.name, rows: () => data.keys, selectable: true, pin: [0],
      columns: [
        ['名称', key => node('span', { class: TEXT_NAME }, key.name)],
        // maskApiKey() of the site: the first four characters, then asterisks.
        ['API 密钥', () => node('div', { class: 'ds-key' }, node('code', { class: 'code text-xs' }, KEY.slice(0, 4) + '***'),
          node('button', { type: 'button', class: 'ds-copy-key', title: '复制到剪贴板', onclick: () => notify('演示里没有真实密钥：教程里的 YOUR_API_KEY 由成员自己替换') }, icon('clipboard', 'sm')))],
        ['分组', key => groupOf(key.group_id)?.name || node('span', { class: 'ds-muted' }, '无分组')],
        ['状态', key => badge(key.status === 'active' ? 'success' : 'gray', key.status === 'active' ? '启用' : '禁用')],
        ['操作', key => node('div', { class: 'flex items-center gap-1' },
          act('使用密钥', 'terminal', 'is-green', { onclick: () => openUseKey(key) }), act('导入到 CCS', 'upload', 'is-green'),
          act('禁用', 'ban', 'is-yellow'), act('编辑', 'edit'), act('删除', 'trash', 'is-danger'))],
      ],
    });
  }

  // The columns named in `pin` stay at the left edge while the table scrolls, so a row keeps its name.
  function listPage({ placeholder, action, search, rows, columns, selectable = false, pin = [] }) {
    const view = { query: '', pageSize: 10, page: 1 }, last = columns.length - 1, offset = Number(selectable), pinned = new Set(pin.map(n => n + offset));
    const input = node('input', { type: 'text', class: 'input', placeholder, autocomplete: 'off', 'aria-label': placeholder });
    const wrapper = node('div', { class: 'table-wrapper ds-table-wrapper' }), slot = node('div', { class: 'ds-fixed' });
    const checkbox = label => node('input', { type: 'checkbox', 'aria-label': label });
    function draw() {
      const found = rows().filter(row => !view.query || search(row).toLowerCase().includes(view.query.toLowerCase()));
      view.page = Math.min(view.page, Math.max(1, Math.ceil(found.length / view.pageSize)));
      const shown = found.slice((view.page - 1) * view.pageSize, view.page * view.pageSize);
      const head = node('tr', {}, [
        selectable && node('th', { scope: 'col', class: 'ds-check ds-th' }, checkbox('全选')),
        ...columns.map(([label], n) => node('th', { scope: 'col', class: `px-5 py-3 text-left text-xs font-medium uppercase tracking-wider text-gray-500 dark:text-dark-400 ds-th${pinned.has(n + offset) ? ' ds-th-pinned' : ''}${n === last ? ' ds-th-actions' : ''}` },
          node('div', { class: 'ds-th-inner' }, node('span', {}, label)))),
      ].filter(Boolean));
      const body = shown.length ? shown.map((row, index) => node('tr', { 'data-row-id': String(row.id), 'data-index': String((view.page - 1) * view.pageSize + index), class: 'hover:bg-gray-50 dark:hover:bg-dark-800 ds-row' }, [
        selectable && node('td', { class: 'ds-check' }, checkbox('选择密钥')),
        ...columns.map(([label, cell], n) => node('td', { class: `${CELL}${pinned.has(n + offset) ? ' ds-cell-pinned' : ''}${n === last ? ' ds-cell-actions' : ''}` }, cell(row))),
      ].filter(Boolean))) : node('tr', {}, node('td', { colspan: String(columns.length + Number(selectable)), class: 'ds-empty' }, icon('inbox', 'xl'), node('p', {}, '暂无数据')));
      wrapper.replaceChildren(node('table', { class: 'w-full min-w-max divide-y divide-gray-200 dark:divide-dark-700' },
        node('thead', { class: 'table-header bg-gray-50 dark:bg-dark-800' }, head),
        node('tbody', { class: 'table-body divide-y divide-gray-200 bg-white dark:divide-dark-700 dark:bg-dark-900' }, body)));
      requestAnimationFrame(markScroll);
      slot.replaceChildren(...(found.length ? [pagination({ total: found.length, ...view,
        onPage: page => { view.page = page; draw(); }, onPageSize: size => { view.pageSize = size; view.page = 1; draw(); } })] : []));
    }
    input.addEventListener('input', () => { view.query = input.value.trim(); view.page = 1; draw(); });
    draw();
    // The two class names the Helper's bridge looks a table up by (native.js, TABLE).
    return node('div', { class: `ds-page table-page-layout${selectable ? ' is-selectable' : ''}` },
      node('div', { class: 'ds-fixed' }, node('div', { class: 'ds-filters' },
        node('div', { class: 'ds-filter-left' }, node('div', { class: 'ds-search' }, icon('search', 'sm'), input)),
        node('div', { class: 'ds-filter-right' }, node('button', { type: 'button', class: 'btn btn-primary', onclick: original }, icon('plus'), action)))),
      node('div', { class: 'ds-scroll layout-section-scrollable' }, node('div', { class: 'ds-card table-scroll-container' }, wrapper)),
      slot);
  }
  // The edge shadows of a table belong to one that really scrolls inside its card.
  function markScroll() {
    for (const wrapper of document.querySelectorAll('.ds-table-wrapper')) wrapper.classList.toggle('is-scrollable', wrapper.scrollWidth > wrapper.clientWidth + 1);
  }
  window.addEventListener('resize', markScroll);
  function pagination({ total, page, pageSize, onPage, onPageSize }) {
    const pages = Math.ceil(total / pageSize);
    const step = (label, glyph, target) => node('button', { type: 'button', class: 'ds-page-btn', 'aria-label': label, disabled: target < 1 || target > pages || target === page, onclick: () => onPage(target) }, icon(glyph));
    const size = node('select', { 'aria-label': '每页条数', onchange: event => onPageSize(Number(event.target.value)) }, [10, 20, 50].map(size => node('option', { value: size }, `${size} 条/页`)));
    size.value = String(pageSize);
    return node('div', { class: 'ds-pagination' },
      node('div', { class: 'ds-page-info' },
        node('p', {}, '显示第 ', node('strong', {}, (page - 1) * pageSize + 1), ' 到 ', node('strong', {}, Math.min(page * pageSize, total)), ' 条，共 ', node('strong', {}, total), ' 条'),
        node('label', { class: 'ds-page-size' }, '每页:', size)),
      node('nav', { class: 'ds-page-nav', 'aria-label': '分页' }, step('上一页', 'chevronLeft', page - 1),
        ...Array.from({ length: pages }, (_, n) => node('button', { type: 'button', class: `ds-page-btn is-number${n + 1 === page ? ' is-active' : ''}`, 'aria-label': `第 ${n + 1} 页`, 'aria-current': n + 1 === page ? 'page' : undefined, onclick: () => onPage(n + 1) }, n + 1)),
        step('下一页', 'chevronRight', page + 1)));
  }
  const themeButton = navPane.querySelector('#demo-theme');
  function themeLabel() {
    themeButton.replaceChildren(icon(demo.isDark() ? 'sun' : 'moon'), node('span', { class: 'ds-label' }, demo.isDark() ? '浅色模式' : '深色模式'));
  }
  function refreshStatuses() {
    for (const cell of document.querySelectorAll('[data-demo-account-status]')) {
      const account = data.accounts.find(item => item.id === Number(cell.dataset.demoAccountStatus));
      cell.textContent = account.schedulable ? '可调度' : '暂停调度';
      cell.className = account.schedulable ? BADGE.success : BADGE.gray;
    }
    // A recharge is the site's own update of the row: only the balance cell is redrawn here.
    for (const cell of document.querySelectorAll('[data-demo-balance]')) {
      const user = data.users.find(item => item.id === Number(cell.dataset.demoBalance));
      if (user) cell.textContent = '$' + fmtBalance(user.balance);
    }
  }

  // ---- A Helper page inside the site (CustomPageView.vue) -----------------------------------------
  function embed(name) {
    const page = PAGES[current()];
    // sub2api hands the page the theme and the interface language in its address.
    const src = new URL(`features/${name}/?token=demo&theme=${demo.isDark() ? 'dark' : 'light'}&lang=zh`, assetRoot).href;
    return node('div', { class: 'ds-custom' }, node('div', { class: 'ds-embed-card' }, node('div', { class: 'ds-embed' }, node('iframe', { class: 'ds-frame', title: page.title, src }))));
  }

  // ---- The Use Key dialog (BaseDialog.vue, UseKeyModal.vue) ---------------------------------------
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
    routedCodexConfigTomlHint: '保存 config.toml 后重启 Codex，客户端会加载远程目录。使用本地文件模式时，还需下载目录并保存到配置中的路径。',
    openaiNote: '请确保配置目录存在。macOS/Linux 用户可运行 mkdir -p ~/.codex 创建目录。',
    openaiNoteWindows: '按 Win+R，输入 %userprofile%\\.codex 打开配置目录。如目录不存在，请先手动创建。',
    opencodeHint: '配置文件路径：~/.config/opencode/opencode.json（或 opencode.jsonc），不存在需手动创建。可使用默认 provider（openai/anthropic/google）或自定义 provider_id。API Key 支持直接配置或通过客户端 /connect 命令配置。示例仅供参考，模型与选项可按需调整。',
  };
  const CLI = { claude: 'Claude Code', gemini: 'Gemini CLI', codex: 'Codex CLI', codexWs: 'Codex CLI (WebSocket)', opencode: 'OpenCode' };
  const SHELLS = [['unix', 'macOS / Linux'], ['cmd', 'Windows CMD'], ['powershell', 'PowerShell']];
  const OPENAI_SHELLS = [['unix', 'macOS / Linux'], ['windows', 'Windows']];
  const TAB = 'whitespace-nowrap py-2.5 px-1 border-b-2 font-medium text-sm transition-colors';
  const TAB_ON = 'border-primary-500 text-primary-600 dark:text-primary-400';
  const TAB_OFF = 'border-transparent text-gray-500 hover:text-gray-700 hover:border-gray-300 dark:text-gray-400 dark:hover:text-gray-300';
  const clientsOf = platform => ({ openai: ['codex', 'codexWs', 'opencode'], gemini: ['gemini', 'codex', 'opencode'], grok: ['grok', 'claude', 'codex', 'opencode'] }[platform] || ['claude', 'codex', 'opencode']);
  const routedCodex = m => m.client === 'codex' && m.platform !== 'openai';
  const descriptionOf = m => routedCodex(m) ? ZH.openaiDescription : m.platform === 'gemini' ? ZH.geminiDescription : ZH.description;
  const noteOf = m => routedCodex(m) ? ZH.openaiNote : (m.platform === 'openai' && m.client !== 'claude' ? (m.tab === 'windows' ? ZH.openaiNoteWindows : ZH.openaiNote) : ZH.note);
  // What the site shows for a client, a system and a key. Every body is built around the key it was given.
  function tutorial(m) {
    const windows = m.tab === 'windows', lead = { unix: 'export ', cmd: 'set ', powershell: '$env:' }[m.tab];
    const quote = value => m.tab === 'cmd' ? value : `"${value}"`;
    if (m.client === 'opencode') {
      const provider = m.platform === 'gemini' ? 'google' : m.platform === 'openai' ? 'openai' : 'anthropic';
      const models = m.platform === 'gemini' ? { 'gemini-2.5-pro': { name: 'Gemini 2.5 Pro' } } : { 'claude-sonnet-4-6': { name: 'Claude Sonnet 4.6' } };
      return [{ path: 'opencode.json', hint: ZH.opencodeHint, content: JSON.stringify({ provider: { [provider]: { npm: `@ai-sdk/${provider}`, options: { baseURL: m.platform === 'gemini' ? `${m.base}/v1beta` : m.api, apiKey: m.key }, models } }, $schema: 'https://opencode.ai/config.json' }, null, 2) }];
    }
    if (m.client === 'codex' || m.client === 'codexWs') { // generateOpenAIFiles and generateRoutedCodexFiles
      const own = m.platform === 'openai', model = own ? 'gpt-5.2' : m.platform === 'gemini' ? 'gemini-2.5-pro' : 'claude-sonnet-4-6';
      const label = own ? 'OpenAI' : m.platform[0].toUpperCase() + m.platform.slice(1), name = own ? 'OpenAI' : 'sub2api';
      return [
        { path: windows ? 'PowerShell' : 'Terminal', content: `${windows ? '$env:' : 'export '}SUB2API_API_KEY="${m.key}"` },
        { path: `${windows ? '%userprofile%\\.codex' : '~/.codex'}/config.toml`, hint: own ? ZH.openaiConfigTomlHint : ZH.routedCodexConfigTomlHint,
          content: `model_provider = "${name}"\nmodel = "${model}"\nreview_model = "${model}"\n\n[model_providers.${name}]\nname = "${own ? 'OpenAI' : `Sub2API ${label}`}"\nbase_url = "${m.api}"\nmodel_catalog_url = "${m.api}/codex/models"\nwire_api = "responses"\n${own ? '' : 'env_key = "SUB2API_API_KEY"\nrequires_openai_auth = false\nsupports_websockets = false\n\n[features]\napi_key_model_discovery = true\n'}` }];
    }
    const shell = { unix: 'Terminal', cmd: 'Command Prompt', powershell: 'PowerShell' }[m.tab];
    if (m.platform === 'gemini') // generateGeminiCliContent
      return [{ path: shell, content: `${lead}GOOGLE_GEMINI_BASE_URL=${quote(m.base)}\n${lead}GEMINI_API_KEY=${quote(m.key)}\n${lead}GEMINI_MODEL=${quote('gemini-2.5-pro')}  # ${ZH.geminiModelComment}` }];
    return [ // generateAnthropicFiles
      { path: shell, content: `${lead}ANTHROPIC_BASE_URL=${quote(m.base)}\n${lead}ANTHROPIC_AUTH_TOKEN=${quote(m.key)}\n${lead}CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` },
      { path: windows ? '%USERPROFILE%\\.claude\\settings.json' : '~/.claude/settings.json', hint: ZH.claudeSettingsHint,
        content: JSON.stringify({ $schema: 'https://json.schemastore.org/claude-code-settings.json', env: { ANTHROPIC_BASE_URL: m.base, ANTHROPIC_AUTH_TOKEN: m.key, CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC: '1' } }, null, 2) }];
  }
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
      // Patched in place, as Vue does: the Helper keeps a reference to this strip.
      button.className = `${TAB} ${item.id === active ? TAB_ON : TAB_OFF}`;
      button.firstElementChild.replaceChildren(icon(glyphOf(item.id), 'sm'), document.createTextNode(item.label));
    });
  }
  async function copyContent(m, content, index) { // composables/useClipboard.ts
    let ok = false;
    if (navigator.clipboard?.writeText) { try { await navigator.clipboard.writeText(content); ok = true; } catch (_) { /* the selection below */ } }
    if (!ok) {
      const area = node('textarea', { class: 'ds-copy-source', readOnly: true, tabindex: '-1', 'aria-hidden': 'true' }); area.value = content;
      document.body.append(area); area.select();
      try { ok = document.execCommand('copy'); } catch (_) { /* ignored */ } area.remove();
    }
    if (!ok || modal !== m) return;
    m.copied = index; renderModal(m);
    setTimeout(() => { m.copied = null; if (modal === m) renderModal(m); }, 2000);
  }
  function fileBlock(m, file, index) {
    const copied = m.copied === index;
    const copy = node('button', { type: 'button', class: `ds-copy${copied ? ' is-done' : ''}`, onclick: () => copyContent(m, file.content, index) },
      icon(copied ? 'check' : 'clipboard', 'xs'), copied ? ZH.copied : ZH.copy);
    return node('div', { class: 'ds-file' },
      file.hint ? node('p', { class: 'ds-hint' }, icon('exclamationCircle', 'xs'), file.hint) : null,
      node('div', { class: 'ds-code' }, node('div', { class: 'ds-code-head' }, node('span', { class: 'ds-code-path', title: file.path }, file.path), copy),
        node('pre', { class: 'ds-pre' }, node('code', {}, file.content))));
  }
  const REGIONS = [
    { name: 'description', when: () => true, build: () => node('p', { class: 'ds-desc' }), update: (el, m) => { el.textContent = descriptionOf(m); } },
    { name: 'clients', when: m => m.clients.length > 0, build: () => node('div', { class: 'ds-tabstrip-wrap' }, node('nav', { class: 'ds-tabstrip is-clients', 'aria-label': 'Client' })),
      update: (el, m) => patchTabs(el.firstElementChild, m.clients, m.client, id => { m.client = id; renderModal(m); }, id => id === 'gemini' ? 'sparkle' : 'terminal') },
    { name: 'shells', when: m => m.shells.length > 0, build: () => node('div', { class: 'ds-tabstrip-wrap' }, node('nav', { class: 'ds-tabstrip', 'aria-label': 'Tabs' })),
      update: (el, m) => patchTabs(el.firstElementChild, m.shells, m.tab, id => { m.tab = id; renderModal(m); }, id => id === 'unix' ? 'apple' : 'windows') },
    { name: 'blocks', when: () => true, build: () => node('div', { class: 'ds-blocks' }),
      update: (list, m) => { list.replaceChildren(...tutorial(m).map((file, index) => fileBlock(m, file, index))); } },
    { name: 'note', when: m => m.client !== 'opencode', build: () => node('div', { class: 'ds-note' }, icon('infoCircle'), node('p')),
      update: (el, m) => { el.lastElementChild.textContent = noteOf(m); } },
  ];
  // Like Vue, an update patches the regions that stay and keeps a comment for a false v-if.
  function renderModal(m) {
    const shells = m.client === 'opencode' ? [] : ['codex', 'codexWs'].includes(m.client) ? OPENAI_SHELLS : SHELLS;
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
  }
  let modal = null, dialogCounter = 0;
  const openDialogs = new Set();
  function openUseKey(key) {
    const platform = groupOf(key.group_id)?.platform || null;
    const m = modal = { key: KEY, platform, tab: 'unix', copied: null, slots: new Map(), leaving: false };
    m.clients = platform ? clientsOf(platform).map(id => ({ id, label: CLI[id] })) : [];
    m.client = { openai: 'codex', gemini: 'gemini' }[platform] || 'claude';
    m.base = SITE; m.api = SITE + '/v1';
    const id = `modal-title-${++dialogCounter}`;
    const close = node('button', { type: 'button', class: 'ds-close', 'aria-label': 'Close modal', onclick: () => closeUseKeyModal() }, icon('x'));
    const body = node('div', { class: 'modal-body' }), wrapper = node('div', { class: 'ds-usekey' });
    const overlay = node('div', { class: 'modal-overlay ds-overlay', role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': id });
    body.append(wrapper);
    overlay.append(node('div', { class: 'modal-content ds-usekey-panel' },
      node('div', { class: 'modal-header' }, node('h3', { id, class: 'modal-title' }, ZH.title), close), body,
      node('div', { class: 'modal-footer' }, node('div', { class: 'ds-footer-end' }, node('button', { type: 'button', class: 'btn btn-secondary', onclick: () => closeUseKeyModal() }, ZH.close)))));
    Object.assign(m, { id, overlay, wrapper });
    if (platform) { wrapper.append(document.createTextNode(''), document.createTextNode('')); renderModal(m); }
    else wrapper.append(node('div', { class: 'ds-warning' }, icon('warning'),
      node('div', {}, node('p', { class: 'ds-warning-title' }, ZH.noGroupTitle), node('p', { class: 'ds-warning-text' }, ZH.noGroupDescription))));
    m.previous = document.activeElement;
    openDialogs.add(id); document.body.classList.add('ds-lock');
    overlay.classList.add('is-enter'); document.body.append(overlay);
    // BaseDialog focuses its first control; <Transition name="modal"> fades the overlay in.
    setTimeout(() => close.focus(), 0);
    requestAnimationFrame(() => requestAnimationFrame(() => overlay.classList.remove('is-enter')));
  }
  function closeUseKeyModal() {
    const m = modal;
    if (!m || m.leaving) return;
    m.leaving = true; openDialogs.delete(m.id); document.body.classList.toggle('ds-lock', openDialogs.size > 0);
    m.previous?.focus?.();
    // <Transition name="modal">: the overlay goes when its 200 ms fade has ended.
    m.overlay.classList.add('is-leave');
    setTimeout(() => { if (modal === m) modal = null; m.overlay.remove(); }, 200);
  }
  document.addEventListener('keydown', event => { if (event.key === 'Escape' && modal && !modal.leaving && [...openDialogs].at(-1) === modal.id) closeUseKeyModal(); });

  render();
  // The address bar names the page that is shown, so a refresh or a shared link opens it again. It is
  // changed once the document has loaded: a script still to come (native.js) reads its own address
  // against the address of the document, and from it the root of the site.
  const route = current();
  if (location.pathname !== pathOf(route + '/')) window.addEventListener('DOMContentLoaded', () => history.replaceState({ route }, '', pathOf(route + '/')), { once: true });
})();
