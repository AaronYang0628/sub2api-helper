// Run in the existing gallery_ui Chromium/CSP fixture. This model is intentionally arithmetically
// self-consistent: unlike broad table fixtures it can catch a repeated multiplier or misplaced FX rate.
'use strict';
const assert = require('node:assert/strict');
module.exports = async function checkPriceDetails(page, origin) {
  const cmp = {status:'ok', source:'catalog', site_cny:'7.20', reference_usd:'1.25', reference_cny:'9.00', difference_cny:'-1.80', percent:'-20.00'};
  const row = {model:'tooltip-example', actual_cost:72, requests:3, input_tokens:1_000_000, output_tokens:62_500, cache_read_tokens:0, cache_write_tokens:0,
    total_tokens:1_062_500, multiplier:0.5, official:{input:1,output:4,cache_read:.25,cache_write:null}, actual:{input:.5,output:2,cache_read:.125,cache_write:null}, comparison:cmp,
    calculation:{reference_model:'example-price-entry', paid:'72', standard_cost:'144', break_even_credits:'90', parts:[
      ['input','1000000','1','1'], ['output','62500','4','0.25'], ['cache_read','0','0.25','0'], ['cache_write','0',null,'0'],
    ].map(([kind,tokens,unit_usd_million,subtotal_usd])=>({kind,tokens,unit_usd_million,subtotal_usd}))}};
  const summary = {scope:'standard',basis:{credits_per_cny:'10',cny_per_usd:'7.20'},break_even_credits_per_usd:'72', reference_at:'2026-12-01T10:17:00Z', reference_stale:true,
    official:{rows:1,actual_cost:'72.00', ...cmp}, custom:null,excluded:0};
  const path = '**/_helper/api/portal/models?*';
  await page.route(path, route=>route.fulfill({json:{catalog:true,group_id:1,groups:[{id:1,name:'公开按量组'}],models:[row],comparison:summary}}));
  try {
    await page.goto(origin+'/_helper/features/pricing?token=x');
    const cells = page.locator('.fv-pricing-row').first(), tip = page.locator('#helper-price-breakdown');
    const hover = async (kind, idx=0) => { await cells.locator(`[data-price-detail="${kind}"]`).nth(idx).hover(); await tip.waitFor(); return tip.innerText(); };
    assert.match(await hover('site'), /72 额度 ÷ 10 额度\/元 ≈ ¥7\.20/);
    const reference = await hover('reference');
    for (const s of ['1,000,000 × US$1 ÷ 1,000,000 ≈ US$1', '62,500 × US$4 ÷ 1,000,000 ≈ US$0.25', '缓存写：0 Token；未使用', '合计 US$1.25 × 7.20 元/美元 ≈ ¥9.00', '上次核验的缓存价', 'example-price-entry']) assert.ok(reference.includes(s), s);
    const delta = await hover('difference');
    for (const s of ['¥9.00 − 本站 ¥7.20 ≈ 节省 ¥1.80', '¥1.80 ÷ ¥9.00', '20.00%', '本行打平：US$1.25 × 72 额度/美元 ≈ 90 额度；实际上游扣了 72 额度', '不是个人充值实付金额']) assert.ok(delta.includes(s), s);
    const cacheUnit = await hover('unit',2);
    assert.match(cacheUnit, /缓存读单价：US\$0\.25 \/ 100 万 Token/);
    assert.match(cacheUnit, /US\$0\.00000025 × 1,000,000 = US\$0\.25/);
    const effective = await hover('effective',1);
    for (const s of ['72 额度 ÷ 144 标准额度 ≈ 0.5 倍', 'US$4 × 0.5 ≈ US$2', '不是这一类 Token 的实测成交价']) assert.ok(effective.includes(s), s);
    for (const i of [4,5,6]) assert.equal(await cells.locator('td').nth(i).locator('[data-price-detail]').count(), 0);
    await page.locator('[data-price-detail="total"]').first().hover(); await tip.waitFor(); assert.match(await tip.innerText(), /不平均各行百分比/);
    await page.keyboard.press('Escape'); await tip.waitFor({state:'detached'});
    // Controls are in the table but the tooltip is not: re-rendering the table must dispose the old value.
    await cells.locator('[data-price-detail="site"]').focus(); await tip.waitFor();
    await page.getByRole('combobox',{name:'时间段'}).selectOption('7'); await tip.waitFor({state:'detached'});
    // Unknown/zero do not turn into a fake free price or percentage. Use the real attachment and formatting code.
    const options = await page.evaluate(({r,s})=>{
      const make=(kind,rec,ss)=>{
        const b=document.createElement('button'); document.body.prepend(b); b.textContent='待核对';
        helperPriceDetail.attach(b,kind,rec,ss); b.focus(); const text=document.querySelector('#helper-price-breakdown')?.textContent || ''; b.blur(); b.remove(); return text;
      };
      const cacheHeavy={...r,price_source:'custom',comparison:{...r.comparison,source:'custom'},calculation:{...r.calculation,parts:[{kind:'cache_read',tokens:'8000000',unit_usd_million:'0.125',subtotal_usd:'1'}]}};
      return [make('reference',cacheHeavy,s),make('difference',{...r,comparison:{...r.comparison,reference_cny:'0.00',difference_cny:'7.20',percent:null}},s),
        make('reference',{...r,comparison:{missing:{reference_cny:'缺少已用 Token 类别的单价'}},calculation:{parts:[{kind:'cache_write',tokens:'997',unit_usd_million:null,subtotal_usd:null}]}},s)];
    },{r:row,s:summary});
    assert.match(options[0], /8,000,000 × US\$0\.125 ÷ 1,000,000 ≈ US\$1/); assert.match(options[0], /管理员补录/);
    assert.match(options[1], /参考额为零，百分比无定义/); assert.doesNotMatch(options[1], /÷ ¥0\.00/);
    assert.match(options[2], /缓存写：997 Token；缺少单价/);
    summary.reference_stale=false; summary.reference_bundled=true;
    await page.goto(origin+'/_helper/features/pricing?token=x');
    assert.match(await page.locator('.fv-cmp-scope').innerText(), /内置参考价 · 快照 2026-12-01 10:17 UTC（非实时）/);
    assert.match(await hover('reference'), /内置参考价（公开目录快照，非实时）/);
    const catalogRoute = '**/_helper/api/portal/catalog';
    await page.route(catalogRoute, route => route.fulfill({json:{catalog:true, prices:true, catalog_bundled:true, catalog_verified_at:summary.reference_at,
      groups:[{id:1,name:'公开按量组',status:'ok',models:[{name:'tooltip-example',price:row.official,price_source:'catalog'}]}]}}));
    try {
      await page.goto(origin+'/_helper/features/catalog?token=x');
      await page.locator('.fv-cat-foot').filter({hasText:'内置参考价 · 公开目录快照 2026-12-01 10:17 UTC（非实时）'}).waitFor();
      assert.match(await page.locator('.fv-cat-price').innerText(), /输入 \$1/);
    } finally { await page.unroute(catalogRoute); }
  } finally { await page.unroute(path); }
};
