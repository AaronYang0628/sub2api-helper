'use strict';
// Shared by the embedded price table and the administrator console. Explain the exact server response
// already on screen; no extra requests, credentials or browser-side pricing engine.
(() => {
  const names = { input: '输入', output: '输出', cache_read: '缓存读', cache_write: '缓存写' };
  const titles = { site: '本站折算价', reference: '参考用量价', difference: '价格对比', unit: '参考单价', effective: '推算单价', total: '汇总计算' };
  const num = value => (typeof value === 'number' && Number.isFinite(value)) ||
    (typeof value === 'string' && /^-?\d+(?:\.\d+)?(?:e[+-]?\d+)?$/i.test(value)) ? String(value) : null;
  const abs = value => value.replace(/^-/, '');
  const zero = value => /^-?0+(?:\.0+)?(?:e[+-]?\d+)?$/i.test(value || '');
  const grouped = digits => digits.replace(/\B(?=(\d{3})+(?!\d))/g, ',');
  const time = value => typeof value === 'string' && Number.isFinite(Date.parse(value))
    ? new Date(value).toISOString().slice(0, 16).replace('T', ' ') + ' UTC' : '';

  function explain(kind, row, summary, category) {
    const cmp = row?.comparison || {}, calc = row?.calculation || {}, basis = summary?.basis || {};
    const source = cmp.source || row?.price_source;
    const ref = source === 'custom' ? '补录参考' : source === 'catalog' ? '官方参考' : '参考';
    const lines = [], add = s => lines.push(s);
    const heading = `${kind === 'unit' || kind === 'effective' ? names[category] || '' : ''}${kind === 'reference' ? ref + '估算' : titles[kind]}`;
    const parts = Array.isArray(calc.parts) ? calc.parts : [];
    const paid = num(kind === 'total' ? cmp.actual_cost : calc.paid);
    const credits = num(basis.credits_per_cny), exchange = num(basis.cny_per_usd);
    const site = num(cmp.site_cny), usd = num(cmp.reference_usd), reference = num(cmp.reference_cny);
    const diff = num(cmp.difference_cny), percent = num(cmp.percent);
    function siteLines() {
      if (paid !== null && credits !== null && !zero(credits) && site !== null) {
        add(`${paid} 额度 ÷ ${credits} 额度/元 ≈ ¥${site}`);
        add('分子是上游已扣的站内额度，不是美元；不再乘倍率或美元汇率。');
      } else {
        add('本站折算价 = 上游实际扣除的额度 ÷ 每元对应的额度。');
        add(cmp.missing?.site_cny || (site === null ? '缺少可用的扣费或折算数据。' : `本站折算 ¥${site}；本次响应未提供完整计算明细。`));
      }
    }
    function exchangeLine() {
      if (usd !== null && exchange !== null && reference !== null) add(`合计 US$${usd} × ${exchange} 元/美元 ≈ ¥${reference}`);
      else if (usd !== null) add(`合计 US$${usd}；${cmp.missing?.reference_cny || '尚无可用的人民币估算'}。`);
      else add(cmp.missing?.reference_cny || '无法完整估算参考费用，不把缺项按零计。');
    }
    function differenceLines() {
      if ((kind !== 'total' && cmp.status !== 'ok') || site === null || reference === null || diff === null) {
        const why = [...new Set(Object.values(cmp.missing || {}).filter(Boolean))].join('；');
        add(`${why || '缺少同一批用量的可比金额'}，不判断便宜或贵。`);
        return;
      }
      const cheaper = diff.startsWith('-') && !zero(diff), equal = zero(diff);
      const delta = abs(diff);
      if (equal) add(`按当前折算口径，本站 ¥${site}，${ref} ¥${reference}，显示差额为 ¥${delta}。`);
      else add(cheaper ? `${ref} ¥${reference} − 本站 ¥${site} ≈ 节省 ¥${delta}` : `本站 ¥${site} − ${ref} ¥${reference} ≈ 多花 ¥${delta}`);
      if (percent !== null && !zero(reference)) add(`¥${delta} ÷ ¥${reference}（${ref}）× 100% ≈ ${zero(percent) && !equal ? '小于 0.01' : abs(percent)}%`);
      else if (percent === null && zero(reference)) add('参考额为零，百分比无定义。');
      else if (percent !== null && zero(reference)) add(`按未舍入参考额计算为 ${abs(percent)}%；不以显示的零值作为分母。`);
      const parity = num(summary?.break_even_credits_per_usd);
      if (parity !== null && credits !== null && exchange !== null && !zero(parity)) {
        const threshold = num(calc.break_even_credits);
        add(`按当前基准，US$1 参考费用 × ${exchange} 元/美元 × ${credits} 额度/元 = ${parity} 额度。`);
        if (threshold !== null && paid !== null && usd !== null) add(`本行打平：US$${usd} × ${parity} 额度/美元 ≈ ${threshold} 额度；实际上游扣了 ${paid} 额度。`);
        else add('相同用量若扣费低于对应的打平额度，便会显示便宜。');
      }
    }
    function priceSource() {
      if (source === 'catalog') add(`来源：${summary?.reference_bundled ? '内置参考价（公开目录快照，非实时）' : '公开价格库'}${time(summary?.reference_at) ? ' · ' + time(summary.reference_at) : ''}${summary?.reference_stale ? '（上次核验的缓存价）' : ''}。`);
      else if (source === 'custom') add('来源：管理员补录，未核验为官方报价；不计入官方价汇总。');
      if (typeof calc.reference_model === 'string' && calc.reference_model) add(`匹配的参考模型：${calc.reference_model}`);
    }
    function caution() {
      add('这是折算估算，不是个人充值实付金额；仅凭汇总记录不能确定折扣原因。');
      add('差距大时先核对：每元额度越多，本站折算价越低；美元汇率越高，参考人民币价越高。再核对模型和各类 Token 的参考单价。');
    }
    if (kind === 'site') {
      siteLines();
      if (time(basis.effective_at)) add(`采用当前折算基准，生效于 ${time(basis.effective_at)}，不是历史成交价。`);
    } else if (kind === 'reference') {
      add('各项：Token 数 × 该类美元单价 ÷ 1,000,000 = 美元小计。');
      for (const [key, label] of Object.entries(names)) {
        const part = parts.find(p => p?.kind === key);
        if (!part) continue;
        const tokens = num(part.tokens), unit = num(part.unit_usd_million), subtotal = num(part.subtotal_usd);
        if (tokens === null) add(`${label}：Token 用量未记录或无效。`);
        else if (unit === null) add(`${label}：${grouped(tokens)} Token；${zero(tokens) ? '未使用，不计费' : '缺少单价，不能按零计'}。`);
        else add(`${label}：${grouped(tokens)} × US$${unit} ÷ 1,000,000${subtotal === null ? '（小计不可用）' : ` ≈ US$${subtotal}`}`);
      }
      if (!parts.length) add('本次响应未提供各类别的精确小计。');
      exchangeLine(); priceSource();
    } else if (kind === 'difference') {
      differenceLines(); priceSource(); caution();
    } else if (kind === 'unit' || kind === 'effective') {
      const part = parts.find(p => p?.kind === category);
      const unit = num(part?.unit_usd_million), categoryName = names[category] || '';
      if (unit !== null) add(`${ref}${categoryName}单价：US$${unit} / 100 万 Token。`);
      else add(`本次响应未提供可核对的${categoryName}参考单价，不能由其他类别推断。`);
      if (kind === 'unit' && unit !== null) {
        if (source === 'custom') add('补录单价本身以美元 / 100 万 Token 填写。');
        else if (source === 'catalog') {
          // Shift the decimal point without rounding; this is a unit conversion, not recalculating a price.
          const [whole, fraction = ''] = unit.split('.');
          if (/^\d+(\.\d+)?$/.test(unit)) {
            const padded = whole.padStart(7, '0');
            const decimal = (padded.slice(0, -6).replace(/^0+(?=\d)/, '') + '.' + padded.slice(-6) + fraction).replace(/0+$/, '').replace(/\.$/, '');
            add(`每 Token US$${decimal} × 1,000,000 = US$${unit} / 100 万 Token。`);
          } else add('公开库每 Token 的美元报价 × 1,000,000，得到本列的每百万 Token 价格。');
        }
      }
      if (kind === 'effective') {
        const standard = num(calc.standard_cost), factor = num(row?.multiplier), effective = num(row?.actual?.[category]);
        if (paid !== null && standard !== null && !zero(standard) && factor !== null) add(`观察到的倍率：${paid} 额度 ÷ ${standard} 标准额度 ≈ ${factor} 倍`);
        const displayedUnit = num((row?.official || row?.custom)?.[category]);
        if (displayedUnit !== null && factor !== null && effective !== null) {
          add(`US$${displayedUnit} × ${factor} ≈ US$${effective} / 100 万 Token`);
          add('此项推算使用最多保留六位小数的单价和倍率，结果也保留至六位；显示为零不一定是免费。');
        }
        else add('只有参考单价、可用扣费和大于零的标准计费同时具备，才能推算。');
        add('把整行的扣费比例应用到参考单价，不是这一类 Token 的实测成交价，也不是上游采购价。此列不用来计算本站折算价。');
      }
      priceSource();
    } else if (kind === 'total') {
      add(`${ref}口径，共 ${num(cmp.rows) ?? '未知数量的'} 个可比模型；先加总各行未舍入的额度和参考美元金额，再换算。`);
      siteLines(); exchangeLine(); differenceLines();
      add('总百分比以总参考额为分母，不平均各行百分比，也不随列表翻页改变。');
      priceSource(); caution();
    }
    return { heading, lines };
  }

  // One body-mounted bubble for both pages: never place tooltip text in a table cell or let
  // horizontally scrolling table containers clip it. Listeners bound while open are disposed
  // even when the row disappears on an async rerender without firing blur/pointerleave.
  const data = new WeakMap();
  let current, tip, session, observer, pinned = false;
  const close = () => {
    session?.abort(); observer?.disconnect(); session = observer = null;
    current?.removeAttribute('aria-describedby'); current = null; pinned = false;
    tip?.remove(); tip = null;
  };
  function position() {
    if (!current?.isConnected) { close(); return; }
    const rect = current.getBoundingClientRect(), viewport = document.documentElement, pad = 8;
    if (rect.bottom <= 0 || rect.top >= viewport.clientHeight || rect.right <= 0 || rect.left >= viewport.clientWidth) { close(); return; }
    const below = viewport.clientHeight - rect.bottom - pad, above = rect.top - pad;
    const up = tip.scrollHeight > below && above > below;
    tip.style.maxHeight = `${Math.max(0, up ? above : below)}px`;
    tip.style.top = `${up ? rect.top - tip.offsetHeight : rect.bottom}px`;
    tip.style.left = `${Math.max(pad, Math.min(rect.left, viewport.clientWidth - tip.offsetWidth - pad))}px`;
  }
  function open(button) {
    if (current === button) return;
    close();
    const {kind, row, summary, category} = data.get(button);
    const {heading, lines} = explain(kind, row, summary, category);
    current = button; session = new AbortController();
    tip = document.createElement('div'); tip.className = 'price-detail-tip'; tip.id = 'helper-price-breakdown'; tip.setAttribute('role', 'tooltip');
    for (const [tag, value] of [['strong', heading], ...(row?.model ? [['small', row.model]] : []), ...lines.map(line => ['p', line])]) {
      const line = document.createElement(tag); line.textContent = value; tip.append(line);
    }
    document.body.append(tip); button.setAttribute('aria-describedby', tip.id);
    const opts = {signal: session.signal};
    document.addEventListener('pointerdown', event => { if (!button.contains(event.target) && !tip.contains(event.target)) close(); }, {...opts, capture:true});
    document.addEventListener('keydown', event => { if (event.key === 'Escape') close(); }, opts);
    window.addEventListener('blur', close, opts); window.addEventListener('pagehide', close, opts);
    window.addEventListener('resize', position, opts); window.addEventListener('scroll', position, {...opts, passive:true, capture:true});
    tip.addEventListener('pointerleave', event => { if (event.pointerType === 'mouse' && !button.contains(event.relatedTarget) && !pinned && !button.matches(':focus-visible')) close(); }, opts);
    observer = new MutationObserver(() => { if (!button.isConnected) close(); }); observer.observe(document.body, {childList:true, subtree:true});
    position();
  }
  function attach(element, kind, row, summary, category) {
    if (!element || !Object.hasOwn(titles, kind)) return element;
    let button = element;
    if (element.tagName !== 'BUTTON') {
      button = document.createElement('button'); button.type = 'button'; button.append(...element.childNodes); element.append(button);
    }
    button.classList.add('price-detail-trigger'); button.dataset.priceDetail = kind;
    data.set(button, {kind, row, summary, category});
    if (!button.hasAttribute('aria-label')) button.setAttribute('aria-label', `${titles[kind]}${names[category] || ''}：${button.textContent}，查看计算说明`);
    let pointerFocus = false;
    button.addEventListener('pointerenter', e => { if (e.pointerType === 'mouse') open(button); });
    button.addEventListener('pointerleave', e => { if (current === button && e.pointerType === 'mouse' && !tip.contains(e.relatedTarget) && !pinned && !button.matches(':focus-visible')) close(); });
    button.addEventListener('pointerdown', () => { pointerFocus = true; });
    button.addEventListener('pointercancel', () => { pointerFocus = false; });
    button.addEventListener('focus', () => { if (!pointerFocus) open(button); });
    button.addEventListener('blur', () => { pointerFocus = false; if (current === button) close(); });
    button.addEventListener('click', () => {
      pointerFocus = false;
      if (current === button && pinned) close();
      else { open(button); pinned = current === button; }
    });
    return element;
  }
  window.helperPriceDetail = { attach };
})();
