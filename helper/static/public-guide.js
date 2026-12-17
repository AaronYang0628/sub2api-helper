/* A shareable handbook never exchanges a token or falls back to a signed-in API. */
'use strict';
(() => {
  const main = document.getElementById('guide-main');
  const login = document.getElementById('guide-login');
  const theme = matchMedia('(prefers-color-scheme: dark)');
  const applyTheme = () => document.documentElement.classList.toggle('dark', theme.matches);
  applyTheme();
  theme.addEventListener('change', applyTheme);
  if (location.search || location.hash) history.replaceState(null, '', location.pathname);

  const controller = new AbortController();
  async function request(endpoint) {
    const response = await fetch('/_helper/api/public' + endpoint, {
      credentials: 'omit', redirect: 'error', cache: /^\/guide\/images\/[0-9a-f]{32}$/.test(endpoint) ? 'default' : 'no-cache', signal: controller.signal,
    });
    if (!response.ok) throw new Error('读取失败');
    return response.json();
  }

  async function open() {
    try {
      const payload = await request('/guide');
      if (controller.signal.aborted) return;
      main.replaceChildren(helperOnboarding.render(payload, request));
      // The server derives the login destination only from the configured site, never a URL parameter.
      if (payload.login_url && /^https?:\/\/[^/?#@\s]+\/login$/.test(payload.login_url)) {
        login.href = payload.login_url;
        login.hidden = false;
      }
    } catch (_) {
      if (controller.signal.aborted) return;
      const message = document.createElement('p');
      message.className = 'onb-empty';
      message.setAttribute('role', 'alert');
      message.textContent = '暂时无法阅读这份教程。请刷新重试，或向管理员确认公开链接是否仍然有效。';
      main.replaceChildren(message);
    }
  }

  // Never restore an old document or an enlarged screenshot from the back/forward cache.
  window.addEventListener('pagehide', () => {
    controller.abort();
    main.replaceChildren();
    login.hidden = true;
    login.removeAttribute('href');
  });
  window.addEventListener('pageshow', event => { if (event.persisted) location.reload(); });
  open();
})();
