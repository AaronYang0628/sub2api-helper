/* Two independent settings. Saving an accent never writes menus or reloads a report. */
'use strict';
window.helperAppearance = (() => {
  const accents = new Map([['teal', '青绿'], ['blue', '蓝色'], ['indigo', '靛紫'], ['amber', '琥珀'], ['rose', '玫红']]);
  function validOrigin(value) {
    try {
      const url = new URL(value);
      return ['http:', 'https:'].includes(url.protocol) && !url.username && !url.password && !url.search && !url.hash && url.pathname === '/' ? url.origin : '';
    } catch (_) { return ''; }
  }

  function accentCard(saved, alive) {
    const preview = el('div', { class: 'accent-sample', 'aria-hidden': 'true' },
      el('span', { class: 'caption' }, '效果预览'),
      el('span', { class: 'accent-pill' }, '已选中'),
      el('span', { class: 'accent-bars' }, [3, 5, 4, 7, 9, 8, 12, 10, 6, 8, 13, 7, 4].map(height =>
        el('i', { style: `height:${height}px` }))), el('span', { class: 'button primary small' }, '主按钮'));
    const choices = el('fieldset', { class: 'accent-choices' }, el('legend', { class: 'sr-only' }, '主题色'));
    const status = el('p', { class: 'caption', role: 'status' });
    const save = button('保存主题色', persist, 'primary');
    const reset = button('恢复默认', () => choose('teal'));
    const inputs = new Map();
    let draft = saved, busy = false;
    function choose(value) {
      draft = value;
      inputs.get(value).checked = true;
      preview.dataset.accent = value;
      save.disabled = busy || draft === saved;
      reset.disabled = busy || draft === 'teal';
      choices.disabled = busy;
      status.className = 'caption';
      status.textContent = draft === saved ? '不改变原站配色、营销横幅和状态提示色。' : '仅在这里预览，保存后生效。';
    }
    async function persist() {
      if (busy || saved === draft) return;
      busy = true; choose(draft);
      let problem;
      try {
        const response = await api('/appearance', 'PUT', { accent: draft });
        if (response?.accent !== draft) throw new Error('未能确认主题色，请重新打开此页核对。');
        if (!alive()) return;
        saved = draft;
        document.documentElement.dataset.accent = saved;
        toast('主题色已保存，其他页面刷新后生效');
      } catch (error) { problem = errorText(error); }
      finally {
        busy = false; choose(draft);
        if (problem) { status.className = 'form-error'; status.textContent = problem; }
      }
    }
    for (const [key, label] of accents) {
      const radio = el('input', { type: 'radio', name: 'accent', value: key, onchange: () => choose(key) });
      inputs.set(key, radio);
      choices.append(el('label', { 'data-accent': key }, radio, el('span', {},
        el('span', { class: 'accent-dot' }, helperIcon('checkCircle')), label)));
    }
    choose(saved);
    const node = card('主题色', '管理台、用户功能页和公开指南共用此颜色。', el('div', { class: 'card-body accent-body' }, choices, preview, status,
      el('div', { class: 'button-group' }, reset, save)));
    node.id = 'system-accent';
    node.canLeave = () => !busy && (draft === saved || confirm('放弃尚未保存的主题色？'));
    return node;
  }

  function menuCard(settings, problem, alive, onSaved) {
    let saved = settings?.public_origin ?? state.status.public_url ?? '';
    const browserOrigin = validOrigin(location.origin);
    const detectedOrigin = () => settings?.sub2api_public_origin || browserOrigin;
    const origin = input('public_origin', saved || detectedOrigin(), 'url', { id: 'menu-public-origin', required: true,
      autocomplete: 'url', spellcheck: 'false', placeholder: 'https://sub2api.example.com' });
    let initial = origin.value, busy = false, locked = false, uncertain = false;
    const feedback = el('p', { class: 'connection-feedback', role: 'status', 'aria-live': 'polite' });
    const status = el('div', { class: 'menu-settings-status' });
    const save = el('button', { type: 'submit', class: 'button primary' }, '保存域名');
    const detect = button('', () => { origin.value = detectedOrigin(); setFeedback('已填入候选地址，保存后生效。'); paint(); });
    const sync = button('同步菜单', () => submit(true));
    const dirty = () => origin.value.trim().replace(/\/+$/, '') !== saved.replace(/\/+$/, '');
    function setFeedback(text, failed = false) {
      feedback.textContent = text;
      feedback.className = `connection-feedback${failed ? ' error' : ''}`;
      feedback.hidden = !text;
    }
    function paint() {
      origin.disabled = busy || locked;
      save.disabled = busy || locked || (!dirty() && Boolean(settings));
      detect.disabled = busy || locked || !detectedOrigin();
      detect.textContent = settings?.sub2api_public_origin ? '使用 sub2api 地址' : '使用当前域名';
      sync.disabled = busy || locked || dirty() || !settings?.ready;
      const message = uncertain ? notice('上次同步未得到确认。当前菜单状态未知，请刷新页面核对。', 'warning')
        : problem ? notice(`菜单状态读取失败：${problem}`, 'warning')
        : settings?.in_sync ? notice('上游菜单与已保存的配置一致。', 'success') : notice('菜单尚未同步到已保存的配置。', 'warning');
      status.replaceChildren(message, ...(settings?.problems || []).map(text => notice(text, 'warning')));
    }
    async function submit(syncing) {
      if (busy || (syncing ? sync : save).disabled) return;
      const value = validOrigin(origin.value.trim());
      if (!value) { setFeedback('请填写完整源地址，例如 https://api.example.com，不含路径、查询参数或账号密码。', true); return; }
      busy = true; node.onBusy?.(true); paint(); setFeedback(syncing ? '正在同步菜单并核对上游结果…' : '正在保存访问域名…');
      try {
        const data = syncing ? await api('/menu-settings/sync', 'POST', {}) : await api('/menu-settings', 'PUT', { public_origin: value });
        if (!alive()) return;
        if (syncing && data?.sync_status !== 'verified') throw new Error('菜单同步结果尚未确认，请刷新页面核对。');
        if (!data || !validOrigin(data.public_origin)) throw new Error('无法确认已保存的地址。');
        settings = data; saved = initial = origin.value = data.public_origin;
        state.status.public_url = saved;
        problem = ''; uncertain = false;
        onSaved(data);
        setFeedback(syncing ? (data.changed ? '菜单已同步，并通过上游回读确认。' : '上游菜单已与当前配置一致。')
          : (data.in_sync ? '访问域名已保存，当前菜单与配置一致。' : '访问域名已保存。点击“同步菜单”后才会更新上游入口。'));
      } catch (error) {
        if (syncing) uncertain = true;
        setFeedback(syncing ? `菜单同步未确认：${errorText(error)}。请刷新页面核对后再重试。` : `访问域名保存失败：${errorText(error)}`, true);
      } finally { busy = false; node.onBusy?.(false); paint(); }
    }
    origin.addEventListener('input', () => { setFeedback(''); paint(); });
    const form = el('form', { class: 'menu-origin-form', onsubmit: event => { event.preventDefault(); submit(false); } },
      field('用户访问域名', origin, '填写用户浏览器访问 sub2api 的域名与协议，不含 /_helper 路径。'),
      el('div', { class: 'button-group' }, detect, save, sync), feedback, status);
    setFeedback(''); paint();
    const node = card('菜单访问地址', '更换域名后，先保存，再同步已有菜单。', el('div', { class: 'card-body' }, form));
    node.id = 'system-menu';
    node.lock = value => { locked = value; paint(); };
    node.recheck = async () => {
      let data;
      try { data = await api('/menu-settings'); }
      catch (error) { problem = errorText(error); }
      if (!alive()) return;
      if (data) {
        const clean = !dirty();
        settings = data; saved = data.public_origin || '';
        if (clean) origin.value = initial = saved;
        problem = ''; uncertain = false; setFeedback('');
      }
      paint();
      onSaved(data || {});
    };
    node.canLeave = () => !busy && !locked && (origin.value === initial || !dirty() || confirm('放弃尚未保存的菜单访问地址？'));
    return node;
  }

  async function page() {
    const version = generation;
    const alive = () => version === generation && authorized;
    const data = await api('/appearance');
    if (!alive()) return [];
    if (!accents.has(data?.accent)) throw new Error('主题色读取失败');
    document.documentElement.dataset.accent = data.accent;
    return [accentCard(data.accent, alive)];
  }
  return { page, menuCard, validOrigin };
})();
