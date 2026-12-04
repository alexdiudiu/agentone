// v53 templates + API docs acceptance.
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
  const spec = await api('/api/openapi.json');
  assert.ok(Object.keys(spec.paths).length >= 20);
  const templates = (await api('/api/agent-templates')).items;
  assert.ok(templates.some(t => t.id === 'csv-analyst'));
  const created = await api('/api/agents/from-template', 'POST',
    {template_id: 'csv-analyst'});
  const draft = await api(`/api/agents/${created.id}/draft`);
  assert.ok(draft.draft.system_prompt.includes('数据分析'));
  assert.equal(draft.draft.capabilities.tools.code, true);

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
    await page.goto(base + '/#/agents');
    await page.waitForSelector('[data-template="csv-analyst"]');
    await page.screenshot({path: path.join(out, 'agent-templates.png'), fullPage: true});
    await page.locator('[data-template="kb-qa"]').click();
    await page.waitForSelector('text=运行装配');
    await page.goto(base + '/#/apidocs');
    await page.waitForSelector('text=OpenAPI JSON');
    const rows = await page.locator('table tbody tr').count();
    assert.ok(rows >= 20);
    await page.locator('[data-copy]').first().click();
    await page.screenshot({path: path.join(out, 'api-docs.png'), fullPage: true});
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({paths: Object.keys(spec.paths).length,
      templates: templates.length, created: created.id,
      api_rows: rows, browser_errors: 0}));
  } finally {
    await browser.close();
    await api(`/api/agents/${created.id}/lifecycle`, 'POST',
      {action: 'offline'}).catch(() => {});
    await api(`/api/agents/${created.id}/lifecycle`, 'POST',
      {action: 'delete'}).catch(() => {});
  }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
