// Actual console assets with fully intercepted API fixtures.
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || 'playwright-core');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const root = path.resolve(__dirname, '..');
(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE,
  });
  try {
    const page = await browser.newPage({viewport: {width: 390, height: 844}});
    const errors = [];
    const decisions = [];
    let changes = [{id: 'delete-proposal', action: 'delete', fact_id: 'old', memory_instance_id: 'mi1',
      current_text: '<img src=x> 旧偏好'}];
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', async route => {
      const request = route.request();
      const url = new URL(request.url());
      const json = body => route.fulfill({json: body});
      if (url.pathname === '/') return route.fulfill({
        contentType: 'text/html', body: fs.readFileSync(path.join(root, 'agentone/web/console/index.html'), 'utf8'),
      });
      if (url.pathname.startsWith('/next/')) return route.fulfill({
        contentType: url.pathname.endsWith('.js') ? 'text/javascript' : 'text/css',
        body: fs.readFileSync(path.join(root, 'agentone/web/console', path.basename(url.pathname)), 'utf8'),
      });
      if (request.method() === 'POST') {
        assert.match(url.pathname, /^\/api\/memory\/changes\/delete-proposal\/(accept|reject)$/);
        decisions.push(url.pathname.split('/').pop());
        changes = [];
        return json({state: 'ACCEPTED'});
      }
      if (url.pathname === '/api/me') return json({role: 'developer', username: 'fixture'});
      if (url.pathname === '/api/memory-instances/mi1') return json({id: 'mi1', name: '验收记忆实例', engine: 'explicit', state: 'ACTIVE', facts_active: 0, facts_candidate: 1, end_users: 0, items_active: 0, retention_days: 30, model_connection_id: null, bindings: [], description: 'fixture'});
      if (url.pathname === '/api/memory/changes') return json({items: changes});
      if (url.pathname === '/api/memory/facts') return json({items: [
        {id: 'candidate', supersedes: 'original-fact', preview: '新偏好'},
      ]});
      return json({items: []});
    });
    await page.addInitScript(() => sessionStorage.setItem('agentone_console_token', 'local-fixture-only'));
    await page.goto('https://agentone.test/#/memory/mi1');
    await page.getByRole('heading', {name: '删除提案', exact: true}).waitFor();
    assert.match(await page.locator('body').innerText(), /更新提案/);
    await page.getByText('<img src=x> 旧偏好', {exact: true}).waitFor();
    assert.equal(await page.locator('.listrow img').count(), 0);
    await page.locator('[data-change-accept]').click();
    await page.getByText('暂无删除提案。', {exact: true}).waitFor();
    assert.deepEqual(decisions, ['accept']);
    changes = [{id: 'delete-proposal', action: 'delete', fact_id: 'old', memory_instance_id: 'mi1', current_text: '旧偏好'}];
    await page.reload();
    await page.locator('[data-change-reject]').click();
    await page.getByText('暂无删除提案。', {exact: true}).waitFor();
    assert.deepEqual(decisions, ['accept', 'reject']);
    assert.deepEqual(errors, []);
    console.log('PASS: 390px UPDATE provenance, DELETE accept/reject, escaped content');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
