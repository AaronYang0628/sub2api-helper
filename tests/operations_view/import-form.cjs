const assert = require('node:assert/strict');

// The calculated receipt is ready to select. Preview alone never writes to the ledger.
module.exports = async function checkImportForm(browser, origin) {
  const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
  const file = Buffer.from('test statement fixture');
  const calls = [];
  try {
    await page.route('**/_helper/api/admin/**', async route => {
      const req = route.request(); const path = new URL(req.url()).pathname.split('/admin/')[1];
      if (path === 'pricing-settings') return route.fulfill({ json: {} });
      if (path === 'group-costs') return route.fulfill({ json: { groups: [], items: [], subscriptions: [], allocations: [], start_date: '2026-12-01', end_date: '2026-12-30' } });
      if (path === 'price-comparison') return route.fulfill({ json: {} });
      if (path === 'analytics/models') return route.fulfill({ json: { groups: [], models: [] } });
      let result;
      if (path === 'connection') result = { configured: true };
      else if (path === 'status') result = { timezone: 'Asia/Shanghai' };
      else if (path === 'operations/cost-items') result = { items: [] };
      else if (path === 'operations') result = { period:'2026-12', items:[], unresolved:[], categories:{ income:[],expense:[] }, summary:{ income:'0.00',expense:'0.00',net:'0.00' }, sync:{state:'never'} };
      else if (path === 'operations/import/preview') {
        assert.equal(req.headers()['content-type'], 'application/octet-stream'); assert.deepEqual(req.postDataBuffer(), file);
        calls.push('preview'); result = { format:'ordering_assistant', preview_id:'test-preview', rows:[
          { key:'one', date:'2026-12-01', paid_time:'00:07', direction:'income', state:'ready', amount:'45.10', reason:'' },
          { key:'two', date:'2026-12-02', direction:'income', state:'duplicate', amount:'25.00', reason:'已导入' }] };
      } else if (path === 'operations/import/confirm') { calls.push(req.postDataJSON()); result = {imported:1}; }
      else throw new Error(`Unexpected request in import fixture: ${path}`);
      await route.fulfill({json:result});
    });
    await page.goto(origin + '/_helper/setup#operations');
    await page.getByRole('button',{name:'导入账单',exact:true}).click();
    const editor = page.locator('#editor[open]');
    await editor.locator('input[type=file]').setInputFiles({name:'sample.xlsx',mimeType:'application/octet-stream',buffer:file});
    await editor.getByRole('button',{name:'预览账单'}).click();
    const confirm = editor.getByRole('button',{name:'确认入账'});
    await confirm.waitFor(); assert.deepEqual(calls,['preview']);
    assert.equal(await editor.getByText('2026-12-01 00:07', {exact:true}).count(), 1);
    assert.equal(await editor.getByText('2026-12-02', {exact:true}).count(), 1);
    assert(await confirm.isDisabled()); assert(await editor.getByRole('checkbox',{name:'选择第 2 笔'}).isDisabled());
    await editor.getByRole('checkbox',{name:'选择第 1 笔'}).check();
    assert.equal(await editor.getByRole('textbox').count(), 0);
    await editor.getByRole('status').filter({ hasText: '收入 ¥45.10' }).waitFor();
    await confirm.click(); await editor.waitFor({state:'hidden'});
    assert.deepEqual(calls,['preview',{preview_id:'test-preview',rows:[{key:'one'}]}]);
  } finally { await page.close(); }
};
