// v51 external MCP acceptance: registration, catalog, call, binding, SSRF.
const {chromium} = require(process.env.PLAYWRIGHT_MODULE);
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');

const fixture = JSON.parse(fs.readFileSync(process.env.AGENTONE_PREVIEW_FIXTURE, 'utf8'));
const base = process.env.AGENTONE_PREVIEW_BASE || 'http://127.0.0.1:32191';
const out = process.env.AGENTONE_EVIDENCE_DIR || 'evidence/v51';
fs.mkdirSync(out, {recursive: true});

async function api(uri, method = 'GET', body) {
  const response = await fetch(base + uri, {
    method,
    headers: {'Content-Type': 'application/json',
      Authorization: 'Bearer ' + fixture.owner_token},
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await response.text();
  const data = text ? JSON.parse(text) : {};
  return {status: response.status, data};
}

(async () => {
  const stamp = Date.now().toString(36).slice(-5);
  const created = await api('/api/mcp/servers', 'POST', {
    name: 'testmcp' + stamp, url: 'http://172.16.3.14:8099/mcp',
    headers: {'X-Test': 'yes'}, timeout_seconds: 10,
  });
  assert.equal(created.status, 201, JSON.stringify(created.data));
  const server = created.data;
  assert.equal(server.has_auth, true);
  const refreshed = await api(`/api/mcp/servers/${server.id}/refresh`, 'POST', {});
  assert.equal(refreshed.status, 200, JSON.stringify(refreshed.data));
  assert.deepEqual(refreshed.data.tools.map(t => t.name).sort(), ['add', 'echo']);
  const called = await api(`/api/mcp/servers/${server.id}/call`, 'POST',
    {tool: 'echo', arguments: {text: 'hello-mcp'}});
  assert.equal(called.status, 200, JSON.stringify(called.data));
  assert.equal(called.data.result.content[0].text, 'hello-mcp');
  const ssrf = await api('/api/mcp/servers', 'POST', {
    name: 'blocked' + stamp, url: 'http://127.0.0.1:8099/mcp', headers: {},
  });
  assert.equal(ssrf.status, 400);

  const draft = await api(`/api/agents/${fixture.agent}/draft`, 'POST', {
    mode: 'configured', runtime_kind: 'container',
    system_prompt: 'Answer directly.',
    capabilities: {mcp_external: [{server_id: server.id, tools: ['echo']}]},
  });
  assert.equal(draft.status, 200, JSON.stringify(draft.data));

  const browser = await chromium.launch({
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE,
    args: ['--disable-features=LocalNetworkAccessChecks,PrivateNetworkAccessChecks,BlockInsecurePrivateNetworkRequests'],
  });
  const errors = [];
  try {
    const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
    page.setDefaultTimeout(60000);
    page.on('pageerror', e => errors.push(e.message));
    await page.goto(base + '/');
    await page.fill('#login-token', fixture.owner_token);
    await page.click('#login-form button');
    await page.waitForSelector('#app:not(.hidden)');
    await page.goto(base + '/#/mcp');
    await page.waitForSelector('text=' + server.name);
    await page.locator('[data-mcp-tools]').first().click();
    await page.waitForSelector('text=工具目录');
    await page.screenshot({path: path.join(out, 'mcp-tools.png'), fullPage: true});
    await page.evaluate(() => { document.querySelector('#modal-root').innerHTML = ''; });

    await page.goto(base + '/#/agents/' + fixture.agent + '?tab=capabilities');
    await page.waitForSelector('.mcp-ext-tool');
    const echo = page.locator(`.mcp-ext-tool[value="echo"]`).first();
    assert.equal(await echo.isChecked(), true);
    await page.locator(`.mcp-ext-tool[value="add"]`).first().check();
    await page.click('#save');
    await page.locator('#toast-root .toast').waitFor();
    await page.screenshot({path: path.join(out, 'mcp-binding.png'), fullPage: true});
    await page.reload();
    await page.waitForSelector('.mcp-ext-tool');
    assert.equal(await page.locator(`.mcp-ext-tool[value="add"]`).first().isChecked(), true);

    // Unbind, then offline/delete through the API.
    const cleared = await api(`/api/agents/${fixture.agent}/draft`, 'POST', {
      mode: 'configured', runtime_kind: 'container',
      system_prompt: 'Answer directly.', capabilities: {},
    });
    assert.equal(cleared.status, 200);
    const offline = await api(`/api/mcp/servers/${server.id}/state`, 'POST',
      {action: 'offline'});
    assert.equal(offline.status, 200);
    const removed = await api(`/api/mcp/servers/${server.id}/state`, 'POST',
      {action: 'delete'});
    assert.equal(removed.status, 200);
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({server: server.name, tools: ['add', 'echo'],
      call: called.data.result.content[0].text, ssrf_blocked: true,
      bound: true, deleted: removed.data.state, browser_errors: 0}));
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
