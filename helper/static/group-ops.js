'use strict';
(() => {
  const BASE = '/group-ops';
  const LIMIT = 100;
  const statuses = {
    scheduled: ['已预约', 'blue'], running: ['进行中', 'green'], restoring: ['恢复中', 'amber'],
    ended: ['已结束'], cancelled: ['已取消'], attention: ['需核对', 'red'],
    pending: ['待执行'], applying: ['生效中', 'blue'], active: ['已生效', 'green'],
    restored: ['已恢复', 'green'], skipped: ['已跳过', 'amber'], conflict: ['冲突', 'amber'], failed: ['失败', 'red'],
    ready: ['待同步', 'blue'], unchanged: ['无变化'], blocked: ['不可同步', 'amber'],
    updated: ['已同步', 'green'], uncertain: ['结果待核对', 'red'],
  };
  const badge = status => pill(...(Object.hasOwn(statuses, status) ? statuses[status] : ['未知状态']));
  const groupName = group => `${group.name} #${group.id}`;
  const billing = group => group.subscription_type === 'subscription' ? '订阅' : '按量';
  const caption = text => el('p', { class: 'caption' }, text);
  const line = (...children) => el('div', { class: 'button-group' }, ...children);
  const option = (value, text) => el('option', { value }, text);
  const rates = groups => table(['分组', '原倍率', '活动倍率', '状态', '说明'], groups.map(g => row([
    groupName(g), `${g.original}×`, `${g.discounted}×`, badge(g.status), g.message || '—',
  ])));

  const themes = { violet: '紫色', blue: '蓝色', teal: '青绿', amber: '琥珀', rose: '玫红' };
  const bannerTheme = value => typeof value === 'string' && Object.hasOwn(themes, value) ? value : 'violet';

  // Local estimate only. The confirmation always uses the server's freshly
  // verified groups and frozen Decimal pairs, never these strings.
  function rateUnits(value) {
    if (!/^\d+(\.\d{1,4})?$/.test(value)) return 0;
    const [whole, fraction = ''] = String(value).split('.');
    return Number(whole) < 1000000 ? Number(whole + fraction.padEnd(4, '0')) : 0;
  }

  function templateCopy(template, groups, amount, predecessors) {
    const cut = rateUnits(amount);
    if (!groups.length || !cut) return '';
    const rates = groups.map(g => {
      const previous = predecessors.get(g.id);
      const current = rateUnits(g.rate_multiplier);
      return previous && rateUnits(previous.discounted) === current ? rateUnits(previous.original) : current;
    });
    if (rates.some(value => value <= cut)) return '';
    const suffix = ` · 倍率直降 ${cut / 10000}×`;
    const names = groups.map(g => g.status === 'active' && g.subscription_type === 'standard' && g.is_exclusive === false &&
      Array.from(g.name).length <= 100 && !/[^\S ]|\p{C}/u.test(g.name) && g.name.trim());
    if (names.every(Boolean)) {
      let title = names.join('、');
      if (template === 'compare') {
        const pairs = rates.map(n => `${n / 10000}× → ${(n - cut) / 10000}×`);
        title = new Set(pairs).size === 1 ? `${title} ${pairs[0]}` : names.map((n, i) => `${n} ${pairs[i]}`).join('，');
      }
      if (Array.from(title + suffix).length <= 100) return title + suffix;
    }
    return `${groups.length} 个分组${suffix}`;
  }

  function bannerPreview(text, theme, seconds, template) {
    const days = Math.floor(seconds / 86400);
    const [hh, mm, ss] = [Math.floor(seconds / 3600) % 24, Math.floor(seconds / 60) % 60, seconds % 60]
      .map(n => el('b', {}, String(n).padStart(2, '0')));
    const preset = template === 'drop' || template === 'compare';
    const copy = preset ? text.split(/( \d{1,6}(?:\.\d{1,4})?×)/).flatMap((part, i, all) => {
      if (i % 2 === 0) return part;
      const before = all[i + 1] === ' →';
      if (!before && all[i - 1] !== ' →' && i !== all.length - 2) return part;
      return [' ', el(before ? 's' : 'strong', {}, part.slice(1))];
    }) : text;
    return el('div', { class: 'go-banner-preview', 'data-banner-theme': bannerTheme(theme), 'aria-label': '活动开始时的横幅预览' },
      el('time', { datetime: `PT${seconds}S` }, el('span', {}, preset ? '限时特惠' : '限时'), days ? `${days} 天` : '', hh, ':', mm, ':', ss),
      el('span', { dir: 'auto' }, copy));
  }

  function campaignInfo(campaign, clock, preview = false, action) {
    const time = value => clock.format(new Date(value));
    return el('div', { class: 'go-info' },
      line(el('strong', {}, campaign.name), preview ? pill('待确认', 'blue') : badge(campaign.status),
        el('span', { class: 'caption' }, `${campaign.platform} · ${campaign.groups.length} 组 · 倍率减 ${campaign.reduction}`), action),
      caption(`开始：${time(campaign.start_at)} · 结束：${time(campaign.end_at)}（站点时区 ${clock.resolvedOptions().timeZone}）`),
      campaign.banner_text?.trim() && (preview ? bannerPreview(campaign.banner_text, campaign.banner_theme,
        Math.round((Date.parse(campaign.end_at) - Date.parse(campaign.start_at)) / 1000), campaign.banner_template)
        : caption(`活动横幅（${themes[bannerTheme(campaign.banner_theme)]}）：${campaign.banner_text}`)));
  }

  function targetDiff(target, open) {
    const { added, updated, removed, changes, description_change: description } = target;
    const byModel = new Map(changes.map(change => [change.model, change]));
    const text = value => el('span', { class: 'go-text' }, value ?? '—');
    const rows = [[added, '新增', 'green'], [updated, '更新', 'blue'], [removed, '删除', 'red']].flatMap(
      ([models, label, tone]) => models.map(model => {
        const change = byModel.get(model);
        return row([model, pill(label, tone), text(change?.before), text(change?.after)]);
      }));
    if (description) rows.push(row(['默认描述', pill('更新', 'blue'), text(description.before || '（空）'), text(description.after || '（空）')]));
    return el('details', { class: 'go-detail', open },
      el('summary', {}, line(el('strong', {}, groupName(target)), badge(target.status),
        el('span', { class: 'caption' }, `新增 ${added.length} · 更新 ${updated.length} · 删除 ${removed.length}${description ? ' · 更新默认描述' : ''}`))),
      target.message && caption(target.message),
      removed.length > 0 && notice(`将删除以下模型的价卡：${removed.join('、')}`, 'warning'),
      rows.length > 0 && table(['项目', '变更', '同步前', '同步后'], rows));
  }

  function syncPreview(data, submit) {
    const ready = data.targets.filter(t => t.status === 'ready');
    const destructive = data.targets.some(t => t.removed.length);
    const ack = input('confirm_removals', 'yes', 'checkbox');
    const confirmButton = button('确认同步', () => {
      if (!destructive || ack.checked) submit(destructive);
    }, destructive ? 'danger' : 'primary', { disabled: destructive });
    ack.onchange = () => { confirmButton.disabled = !ack.checked; };
    return [line(el('strong', {}, `来源：${groupName(data.source)}`), caption(`${ready.length} 个目标分组待同步`)),
      data.targets.map(t => targetDiff(t, data.targets.length <= 3 || t.removed.length > 0 || t.status === 'blocked')),
      destructive && el('label', { class: 'check-row' }, ack, '我确认删除以上目标分组独有的模型价卡'),
      ready.length && data.token ? confirmButton : caption('没有可确认的同步变更。')];
  }

  function editor({ groups: initialGroups, native_ui, unavailable_count, campaigns: initialCampaigns }, { sync, clock, root, write, requestApi, signal }) {
    // Each editor tracks its own shallow snapshot so in-place figure refreshes never hide changes from the sibling.
    const groups = initialGroups.map(group => ({ ...group }));
    let campaigns = initialCampaigns;
    const platforms = new Map(groups.map(g => [g.platform, g.platform_name || g.platform]));
    const platform = el('select', { name: 'platform' }, [...platforms].map(([id, label]) => option(id, label)));
    platform.value = groups.find(g => g.status === 'active')?.platform || groups[0].platform;
    const source = el('select', { name: 'source_id' });
    const mode = el('select', { name: 'mode' }, option('merge', '合并'), option('mirror', '镜像'));
    const description = input('include_description', 'yes', 'checkbox');
    const name = input('name', '', 'text', { maxlength: 80, placeholder: '留空自动命名' });
    const template = el('select', { name: 'banner_template' }, option('custom', '自定义（可留空）'),
      option('drop', '倍率直降'), option('compare', '前后对比'));
    const banner = input('banner_text', '', 'text', { maxlength: 100, placeholder: '留空不展示，最多 100 字' });
    const bannerField = field('活动横幅', banner);
    // A template never writes to the manual draft. Copying is an explicit,
    // one-way switch to custom mode, after which the text no longer tracks rates.
    let currentCopy = '';
    const customize = button('转为自定义', () => {
      if (!banner.value.trim()) banner.value = currentCopy;
      template.value = 'custom';
      invalidate();
      banner.focus();
    }, 'link small');
    const templateHelp = caption('');
    const templateField = el('div', { class: 'go-template' }, line(el('strong', {}, '活动横幅'), customize), templateHelp);
    const themeChoices = el('fieldset', { class: 'go-themes' }, el('legend', {}, '横幅主题色'),
      el('div', { class: 'checklist' }, Object.entries(themes).map(([value, label]) =>
        el('label', { class: 'check-chip', 'data-banner-theme': value },
          input('banner_theme', value, 'radio', { checked: value === 'violet' }), label))));
    const theme = () => bannerTheme(themeChoices.querySelector(':checked')?.value);
    const liveBanner = el('div', {});
    const bannerEditor = el('div', { class: 'go-banner' },
      el('div', { class: 'go-banner-fields' }, field('横幅模板', template), bannerField, templateField),
      caption('分组全部生效后，向原站所有登录用户展示横幅和倒计时。需开启页内增强和入口注入，请勿填写内部信息。'),
      themeChoices, liveBanner);
    const bannerWarning = notice('未开启原生页面增强，横幅暂不展示。活动倍率仍可生效。', 'warning');
    const reduction = input('reduction', '0.1', 'text', { inputmode: 'decimal' });
    const duration = el('select', { name: 'duration_minutes' }, option(720, '半天'), option(1440, '1 天'),
      option(4320, '3 天'), option(10080, '1 周'), option(20160, '2 周'), option(43200, '1 个月（30 天）'));
    const startMode = el('select', { name: 'start_mode' }, option('now', '立即开始'), option('scheduled', '预约开始'));
    const start = input('start_at', '', 'datetime-local');
    const scheduled = field('预约时间', start, `浏览器本地时间 · ${Intl.DateTimeFormat().resolvedOptions().timeZone}`);
    const selection = el('div', { class: 'go-selection' });
    const count = el('span', { class: 'caption', role: 'status' });
    const fields = el('div', { class: 'go-fields' }, field('平台', platform), sync
      ? [field('来源分组', source), field('同步方式', mode), el('label', { class: 'check-row' }, description, '同时同步默认描述')]
      : [field('活动名称', name), field('倍率减值', reduction), field('持续时间', duration), field('开始方式', startMode), scheduled, bannerEditor]);
    const hint = caption(sync
      ? '合并会更新同名模型、补齐缺失模型，保留目标独有的价卡。镜像会删除目标独有的价卡。价卡以预览时重新读取的结果为准。'
      : '减的是分组默认倍率，影响余额扣费、订阅额度及跟随默认倍率的图片等项目。用户专属倍率优先。到期自动恢复，停机或上游缓存可能导致延迟。');
    const previewLabel = sync ? '预览同步' : '预览活动';
    const preview = button(previewLabel, requestPreview, 'primary');
    const output = el('div', { class: 'go-output', 'aria-live': 'polite' });
    const controls = el('div', { class: 'go-stack' },
      unavailable_count > 0 && notice(`${unavailable_count} 个分组配置不完整，未列入可选范围，请在原站核对。`, 'warning'),
      fields, !sync && bannerWarning, selection, hint, line(preview, count));
    let version = 0, checks = [], hasPreview = false, previewing = false;
    const selected = () => checks.filter(box => box.checked);
    const byId = new Map(groups.map(g => [g.id, g]));
    const samePlatform = () => groups.filter(g => g.platform === platform.value);

    function updateBanner() {
      const custom = template.value === 'custom';
      bannerField.hidden = !custom;
      templateField.hidden = custom;
      currentCopy = banner.value.trim();
      if (!custom) {
        const choices = selected().map(box => byId.get(Number(box.value)));
        const at = startMode.value === 'scheduled' ? Date.parse(start.value) : NaN;
        const predecessors = new Map((campaigns || []).filter(c => Date.parse(c.end_at) <= at)
          .flatMap(c => c.groups.filter(g => g.status === 'active').map(g => [g.id, g])));
        currentCopy = templateCopy(template.value, choices, reduction.value.trim(), predecessors);
        customize.textContent = banner.value.trim() ? '恢复自定义草稿' : '转为自定义';
        customize.disabled = !currentCopy && !banner.value.trim();
        templateHelp.textContent = !choices.length ? '请先选择参与分组，横幅将自动填入组名和倍率减值。'
          : !currentCopy ? '请核对分组倍率与减值，减后须大于 0。'
            : '仅显示公开按量组名称。包含其他分组或文案过长时，改用分组数量。最终文案以活动预览为准。';
      }
      bannerWarning.hidden = native_ui || !currentCopy;
      if (currentCopy) liveBanner.replaceChildren(bannerPreview(currentCopy, theme(), Number(duration.value) * 60, template.value));
      else liveBanner.replaceChildren();
    }

    // Compare the actual inputs, not preview validity or the periodically refreshed figures.
    const draft = () => JSON.stringify([...controls.querySelectorAll('input, select')].map(node => [node.value, node.checked]));

    // Only a preview of the current inputs may arm the one-shot confirmation.
    function invalidate() {
      version++;
      hasPreview = false;
      previewing = false;
      output.replaceChildren();
      if (!sync) updateBanner();
      const n = selected().length;
      count.textContent = `已选 ${n} 组，最多 ${LIMIT} 组`;
      preview.textContent = previewLabel;
      preview.disabled = !n || n > LIMIT || (sync && !source.value);
      for (const box of checks) box.disabled = !box.checked && n >= LIMIT;
    }

    // Drop an armed or in-flight preview without resetting inputs, selections or a completed sync result.
    function invalidatePreview() {
      if (hasPreview || previewing) invalidate();
      else version++;
    }

    function detail(g) {
      if (sync) return g.model_count == null ? '价卡数未知' : `${g.model_count} 条价卡`;
      return g.rate_multiplier == null ? '倍率待核对' : `${g.rate_multiplier}×`;
    }
    function refreshFigures(rows, latest) {
      const fresh = new Map(rows.map(g => [g.id, g]));
      const tracked = selected().map(box => byId.get(Number(box.value)));
      if (sync && source.value && byId.has(Number(source.value))) tracked.push(byId.get(Number(source.value)));
      const keys = sync
        ? ['platform', 'subscription_type', 'status', 'name', 'is_exclusive', 'rate_multiplier', 'model_count']
        : ['platform', 'subscription_type', 'status', 'name', 'is_exclusive', 'rate_multiplier'];
      const changed = tracked.some(group => {
        const live = fresh.get(group.id);
        return !live || keys.some(key => group[key] !== live[key]);
      });
      const campaignsChanged = !sync && latest !== undefined && JSON.stringify(campaigns) !== JSON.stringify(latest);
      if (latest !== undefined) campaigns = latest;
      for (const group of groups) {
        const live = fresh.get(group.id);
        const matches = live?.platform === group.platform && live.subscription_type === group.subscription_type;
        group.rate_multiplier = matches ? live.rate_multiplier : null;
        group.model_count = matches ? live.model_count : null;
        if (!sync) group.is_exclusive = matches && live.name === group.name && live.status === 'active' ? live.is_exclusive : null;
      }
      for (const node of selection.querySelectorAll('[data-go-id]')) node.textContent = detail(byId.get(Number(node.dataset.goId)));
      if ((changed || campaignsChanged) && (hasPreview || previewing)) invalidate();
      else if (!sync && !output.childElementCount) updateBanner();
    }

    function showTargets() {
      const choices = samePlatform().filter(g => !sync || g.id !== Number(source.value));
      checks = [];
      const list = el('div', { class: 'go-choices' }, choices.map(g => {
        const active = g.status === 'active';
        const box = input('group_ids', g.id, 'checkbox', { disabled: !active });
        if (active) checks.push(box);
        return el('label', { class: 'check-chip' }, box, el('span', { class: 'go-name' }, groupName(g)),
          el('span', { class: 'caption', 'data-go-id': g.id }, detail(g)), pill(billing(g), g.subscription_type === 'subscription' ? 'blue' : ''),
          g.is_exclusive && pill('专属', 'amber'), !active && pill('未启用'));
      }));
      function selectAll(label, type) {
        const ids = new Set(choices.filter(g => !type || g.subscription_type === type).map(g => g.id));
        const set = checks.filter(box => ids.has(Number(box.value)));
        return button(label, () => {
          if (new Set([...selected(), ...set]).size > LIMIT) return toast(`一次最多选择 ${LIMIT} 个分组。`, true);
          set.forEach(box => { box.checked = true; });
          invalidate();
        }, 'link small', { disabled: !set.length || set.length > LIMIT });
      }
      selection.replaceChildren(line(el('strong', {}, sync ? '目标分组' : '参与分组'), selectAll('全选'),
        selectAll('全选按量', 'standard'), selectAll('全选订阅', 'subscription'),
        button('清空', () => { checks.forEach(box => { box.checked = false; }); invalidate(); }, 'link small')),
      choices.length ? list : caption('该平台没有其他分组。'));
      invalidate();
    }

    function showPlatform() {
      if (sync) source.replaceChildren(option('', '请选择来源分组'), ...samePlatform().filter(g => g.status === 'active').map(g =>
        option(g.id, `${groupName(g)} · ${billing(g)}${g.is_exclusive ? ' · 专属' : ''}`)));
      showTargets();
    }

    function payload() {
      const common = { platform: platform.value, group_ids: selected().map(box => Number(box.value)) };
      if (sync) return { ...common, source_id: Number(source.value), mode: mode.value, include_description: description.checked };
      const amount = reduction.value.trim(), minutes = Number(duration.value);
      if (!rateUnits(amount)) return '倍率减值须大于 0 且小于 1000000，最多 4 位小数。';
      if (!minutes) return '请选择活动持续时间。';
      const at = startMode.value === 'scheduled' ? new Date(start.value) : null;
      if (at && !Number.isFinite(at.getTime())) return '请选择有效的本地预约时间。';
      const copy = template.value === 'custom' ? { banner_text: banner.value.trim() } : { banner_template: template.value };
      return { ...common, ...copy, name: name.value.trim(), banner_theme: theme(), reduction: amount,
        duration_minutes: minutes, start_at: at?.toISOString() || null };
    }

    async function requestPreview() {
      if (preview.disabled || root.disabled) return;
      invalidate();
      const body = payload();
      if (typeof body === 'string') return output.append(notice(body, 'error'));
      const path = sync ? '/sync' : '/campaigns', request = version;
      previewing = true;
      preview.disabled = true;
      preview.textContent = '正在预览…';
      try {
        const data = await requestApi(`${BASE}${path}/preview`, 'POST', body, { signal });
        if (request !== version || !root.isConnected) return;
        previewing = false;
        hasPreview = true;
        const submit = removals => confirmPreview(request, path, data.token, removals);
        const content = sync ? syncPreview(data, submit) : [campaignInfo(data.preview, clock, true),
          !body.start_at && caption('立即开始的活动以确认创建时为起点，以上为预计时间。'), rates(data.preview.groups),
          button('确认创建', () => submit(false), 'primary', { disabled: !data.token })];
        if (!sync) {
          currentCopy = data.preview.banner_text;
          customize.disabled = !currentCopy && !banner.value.trim();
          bannerWarning.hidden = native_ui || !currentCopy;
        }
        liveBanner.replaceChildren();
        output.replaceChildren(caption('请核对以下变更。预览 5 分钟内有效，只能确认一次。'), ...content.flat().filter(Boolean));
      } catch (error) {
        if (request === version && !signal.aborted) output.replaceChildren(notice(error.status && error.status !== 422 ? error.message
          : sync ? '无法预览同步，请检查来源与目标分组的模型定价。'
            : '无法预览活动，请检查开始时间、倍率减值和持续时间。', 'error'));
      } finally {
        if (request === version) {
          previewing = false;
          preview.disabled = false;
          preview.textContent = previewLabel;
        }
      }
    }

    async function confirmPreview(request, path, token, removals) {
      if (request !== version || !root.isConnected || root.disabled || !token) return;
      invalidate();
      output.append(caption(sync ? '正在逐组同步…' : '正在创建活动…'));
      try {
        const result = await write(path + '/confirm', removals ? { token, confirm_removals: true } : { token }, 'POST', sync ? 'sync' : 'campaign');
        if (!root.isConnected) return;
        checks.forEach(box => { box.checked = false; });
        if (sync) {
          mode.value = 'merge';
          description.checked = false;
        } else {
          name.value = banner.value = start.value = '';
          template.value = 'custom';
          themeChoices.querySelector('[value="violet"]').checked = true;
          startMode.value = 'now';
          scheduled.hidden = true;
        }
        invalidate();
        saved = draft();
        if (sync) output.append(el('strong', {}, '同步结果'), table(['目标分组', '状态', '说明'],
          result.results.map(t => row([groupName(t), badge(t.status), t.message || '—']))));
        else toast('活动已创建，请在活动列表核对各组状态。');
      } catch (error) {
        const message = [409, 410, 412].includes(error.status) ? '预览已失效或分组已变化，请重新预览。'
          : '无法确认操作结果，请先核对活动列表或原站分组设置，勿重复提交。';
        output.replaceChildren(notice(message, 'error'));
      }
    }

    platform.onchange = showPlatform;
    source.onchange = showTargets;
    scheduled.hidden = true;
    startMode.onchange = () => { scheduled.hidden = startMode.value !== 'scheduled'; };
    controls.addEventListener('input', invalidate);
    controls.addEventListener('change', invalidate);
    showPlatform();
    let saved = draft();
    const title = sync ? '分组描述同步' : '营销活动';
    const descriptionText = sync ? '同步同平台分组的模型定价，勾选后同时复制默认描述。请先预览每个目标的价格变更。' : '限时倍率优惠：选择参与分组和倍率减值，预览后再确认活动。';
    return { node: card(title, descriptionText, el('div', { class: 'card-body go-stack' }, controls, output)),
      invalidate, invalidatePreview, refreshFigures, dirty: () => draft() !== saved };
  }

  async function page() {
    let data;
    try { data = await api(BASE); }
    catch (error) {
      if (error?.name === 'AbortError' || error?.status === 401) throw error;
      /* The local activity log does not require an upstream connection. */
    }
    const campaignRoot = el('fieldset', { class: 'group-ops', 'data-group-mode': 'campaign', 'aria-label': '营销活动' });
    const syncRoot = el('fieldset', { class: 'group-ops', 'data-group-mode': 'sync', 'aria-label': '分组描述同步' });
    const zone = data?.timezone || state.status.timezone;
    const clock = new Intl.DateTimeFormat('zh-CN', { timeZone: zone, dateStyle: 'medium', timeStyle: 'medium', hour12: false });
    const log = el('div', { class: 'go-log' });
    const logHint = caption('');
    const warning = el('div', { role: 'status' });
    const previews = new AbortController();
    const connected = () => campaignRoot.isConnected || syncRoot.isConnected;
    let campaigns = null, reading = null, directory = null, busy = false;

    function setBusy(value) {
      busy = value;
      campaignRoot.disabled = syncRoot.disabled = value;
    }

    async function requestApi(...args) {
      try { return await api(...args); }
      catch (error) {
        if (connected() && error.status === 401) disconnected();
        throw error;
      }
    }

    const campaignForm = data?.groups.length ? editor(data, { sync: false, clock, root: campaignRoot, write, requestApi, signal: previews.signal }) : null;
    const syncForm = data?.groups.length ? editor(data, { sync: true, clock, root: syncRoot, write, requestApi, signal: previews.signal }) : null;
    campaignRoot.canLeave = () => !campaignForm?.dirty() || confirm('「营销活动」有未保存的更改，确认放弃并离开？');
    syncRoot.canLeave = () => !syncForm?.dirty() || confirm('「分组描述同步」有未保存的更改，确认放弃并离开？');

    async function refreshDirectory() {
      if ((!campaignForm && !syncForm) || !connected()) return;
      directory?.abort();
      const controller = directory = new AbortController();
      try {
        const result = await requestApi(BASE, 'GET', undefined, { signal: controller.signal });
        if (!controller.signal.aborted && connected()) {
          campaignForm?.refreshFigures(result.groups, result.campaigns);
          syncForm?.refreshFigures(result.groups, result.campaigns);
        }
      } catch (_) {
        if (!controller.signal.aborted && connected()) {
          campaignForm?.refreshFigures([]);
          syncForm?.refreshFigures([]);
        }
      } finally { if (directory === controller) directory = null; }
    }

    function deleteAction(c) {
      if (c.status !== 'ended' || !c.groups.length || !c.groups.every(g => ['restored', 'cancelled'].includes(g.status))) return;
      return button('删除', async event => {
        event.preventDefault(); // Leave the summary collapsed when the operator cancels.
        if (campaignRoot.disabled || !confirm(`确认删除已结束的活动「${c.name}」？只删除本站活动记录，保留审计记录，不修改分组倍率。`)) return;
        try {
          await write(`/campaigns/${c.id}`, undefined, 'DELETE', 'delete');
          if (campaignRoot.isConnected) paint(campaigns.filter(item => item.id !== c.id), false);
        } catch (error) {
          if (campaignRoot.isConnected) toast(error.status === 409 ? error.message : '无法确认活动是否已删除，请稍后核对活动列表。', true);
        }
      }, 'small danger');
    }

    function paint(items, refresh = true) {
      warning.replaceChildren();
      if (campaigns && JSON.stringify(campaigns) === JSON.stringify(items)) return;
      if (refresh && campaigns) refreshDirectory();
      campaigns = items;
      const expanded = new Map([...log.querySelectorAll('details')].map(d => [d.dataset.campaignId, d.open]));
      log.replaceChildren(...items.map(c => {
        const open = expanded.get(c.id) ?? !['ended', 'cancelled'].includes(c.status);
        const stop = c.status === 'scheduled' ? '取消预约' : c.status === 'running' ? '提前结束' : '';
        return el('details', { class: 'go-detail', 'data-campaign-id': c.id, open },
          el('summary', {}, campaignInfo(c, clock, false, deleteAction(c))), rates(c.groups),
          stop && button(stop, async () => {
            if (campaignRoot.disabled || !confirm(`确认${stop}「${c.name}」？已生效的分组将尝试恢复原倍率。`)) return;
            try { await write(`/campaigns/${c.id}/stop`, {}, 'POST', 'stop'); }
            catch (_) { if (campaignRoot.isConnected) toast('无法确认活动是否已停止，请核对活动状态。', true); }
          }, 'small danger'));
      }));
      logHint.textContent = items.length ? '各分组独立执行和恢复。遇到冲突或失败时，请在原站核对实际倍率。' : '暂无营销活动';
    }

    async function readCampaigns() {
      const controller = reading = new AbortController();
      try {
        const result = await requestApi(`${BASE}/campaigns`, 'GET', undefined, { signal: controller.signal });
        if (!controller.signal.aborted) paint(result.campaigns);
      } catch (_) {
        if (!controller.signal.aborted) warning.replaceChildren(notice('暂时无法更新活动状态，请稍后核对。', 'warning'));
      } finally { if (reading === controller) reading = null; }
    }

    async function write(path, body, method = 'POST', actor = '') {
      setBusy(true);
      reading?.abort(); // Discard polls started before a create, stop or delete, even during JSON parsing.
      if (actor !== 'delete') directory?.abort();
      if (actor === 'campaign') syncForm?.invalidatePreview();
      else if (actor === 'sync') campaignForm?.invalidatePreview();
      else if (actor === 'stop') {
        campaignForm?.invalidatePreview();
        syncForm?.invalidatePreview();
      }
      try {
        const result = await requestApi(BASE + path, method, body);
        if (campaignRoot.isConnected && result.campaign) paint([result.campaign, ...(campaigns || []).filter(c => c.id !== result.campaign.id)]);
        if (result.results) refreshDirectory();
        return result;
      } finally { setBusy(false); }
    }

    const fallbackCard = (title, descriptionText, unavailable) => card(title, descriptionText,
      data ? empty('暂无分组') : el('div', { class: 'card-body' }, notice(unavailable, 'warning')));
    const campaignCard = campaignForm?.node || fallbackCard('营销活动', '限时倍率优惠：选择参与分组和倍率减值，预览后再确认活动。', '分组目录暂时无法读取，仍可查看和停止已有活动。');
    campaignCard.append(el('section', { class: 'go-history' }, el('div', { class: 'go-history-head' },
      el('h3', {}, '活动列表'), logHint), warning, log));
    campaignRoot.append(campaignCard);
    syncRoot.append(
      syncForm?.node || fallbackCard('分组描述同步', '同步同平台分组的模型定价，勾选后同时复制默认描述。请先预览每个目标的价格变更。', '分组目录暂时无法读取，请稍后重试。'));
    if (data) paint(data.campaigns);
    else await readCampaigns();

    // The router may discard a stale response or remove a whole page wrapper at once.
    setTimeout(() => {
      if (!connected()) return;
      const timer = campaignRoot.isConnected ? setInterval(() => {
        if (campaignRoot.isConnected && !document.hidden && !busy && !reading) readCampaigns();
      }, 15000) : null;
      const observer = new MutationObserver(() => {
        if (!campaignRoot.isConnected) {
          clearInterval(timer);
          reading?.abort();
        }
        if (connected()) return;
        clearInterval(timer);
        reading?.abort();
        directory?.abort();
        previews.abort();
        observer.disconnect();
      });
      observer.observe(main, { childList: true, subtree: true });
    }, 0);
    return [campaignRoot, syncRoot];
  }

  window.helperGroupOps = { page };
})();
