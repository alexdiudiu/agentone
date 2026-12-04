// v53 acceptance: external MCP approval binding round-trips through the UI.
const {chromium} = require(process.env.PLAYWRIGHT_MODULE);
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');

const fixture = JSON.parse(fs.readFileSync(process.env.AGENTONE_PREVIEW_FIXTURE, 'utf8'));
const base = process.env.AGENTONE_PREVIEW_BASE || 'http://127.0.0.1:32191';
const out = process.env.AGENTONE_EVIDENCE_DIR || 'evidence/v53';
fs.mkdirSync(out, {recursive: true});

async function api(uri, method = 'GET', body) {
  const response = await fetch(base + uri, {
    method,
    headers: {'Content-Type': 'application/json',
      Authorization: 'Bearer ' + fixture.owner_token},
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await response.text();
  if (!response.ok) throw new Error(`${method} ${uri} -> ${response.status} ${text}`);
  return text ? JSON.parse(text) : {};
}

(async () => {
  const saved = await api(`/api/agents/${fixture.agent}/draft`, 'POST', {
    mode: 'configured', runtime_kind: 'container',
    system_prompt: 'Answer directly.',
    capabilities: {approval: {tools: {mcp_external: true}}},
  });
  assert.ok(saved.id);
  const draft = await api(`/api/agents/${fixture.agent}/draft`);
  assert.equal(draft.draft.capabilities.approval.tools.mcp_external, true);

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
    await page.goto(base + '/#/agents/' + fixture.agent + '?tab=capabilities');
    await page.waitForSelector('#appr-mcp');
    assert.equal(await page.locator('#appr-mcp').isChecked(), true);
    await page.locator('#appr-code').check();
    await page.click('#save');
    await page.locator('#toast-root .toast').waitFor();
    await page.reload();
    await page.waitForSelector('#appr-mcp');
    assert.equal(await page.locator('#appr-code').isChecked(), true);
    assert.equal(await page.locator('#appr-mcp').isChecked(), true);
    await page.screenshot({path: path.join(out, 'approval-binding.png'), fullPage: true});
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({mcp_external: true, code: true, browser_errors: 0}));
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
