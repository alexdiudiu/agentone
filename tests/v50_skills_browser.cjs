// v50 skill package acceptance: API contract + real console UI.
const {chromium} = require(process.env.PLAYWRIGHT_MODULE);
const {execFileSync} = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');

const fixture = JSON.parse(fs.readFileSync(process.env.AGENTONE_PREVIEW_FIXTURE, 'utf8'));
const base = process.env.AGENTONE_PREVIEW_BASE || 'http://127.0.0.1:32191';
const out = process.env.AGENTONE_EVIDENCE_DIR || 'evidence/v50';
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
  if (!response.ok) throw new Error(`${method} ${uri} -> ${response.status} ${text}`);
  return data;
}

function inspectZip(file) {
  return JSON.parse(execFileSync('python3', ['-c', `
import json, sys, zipfile
z = zipfile.ZipFile(sys.argv[1])
print(json.dumps({"names": sorted(z.namelist()),
                  "skill": json.loads(z.read("skill.json"))}, ensure_ascii=False))
`, file], {encoding: 'utf8'}));
}

(async () => {
  // API contract: package, second version, diff, test, export.
  const stamp = Date.now().toString(36).slice(-5);
  const parameters = {
    type: 'object', required: ['amount'],
    properties: {amount: {type: 'number'},
                 currency: {type: 'string', enum: ['CNY', 'USD']}},
  };
  const created = await api('/api/skills/package', 'POST', {
    name: 'skill-api-' + stamp, description: 'api package',
    instructions: 'Step 1: check the amount.',
    parameters,
    files: [{path: 'scripts/check.py', content_b64: Buffer.from('print(1)').toString('base64')},
            {path: 'docs/guide.md', content_b64: Buffer.from('# guide').toString('base64')}],
  });
  const second = await api(`/api/skills/${created.id}/versions/package`, 'POST', {
    instructions: 'Step 2: check the amount twice.', parameters: {},
    files: [{path: 'docs/guide.md', content_b64: Buffer.from('# guide v2').toString('base64')}],
  });
  const detail = await api(`/api/skills/${created.id}/versions/${created.version_id}`);
  assert.equal(detail.files.length, 2);
  const diff = await api(`/api/skills/${created.id}/versions/${second.version_id}/diff`);
  assert.deepEqual(diff.files_removed, ['scripts/check.py']);
  assert.ok(diff.instructions.some(line => line.includes('Step 2')));
  const good = await api(`/api/skills/${created.id}/versions/${created.version_id}/test`,
    'POST', {parameters: {amount: 5, currency: 'CNY'}});
  assert.equal(good.ok, true);
  const bad = await api(`/api/skills/${created.id}/versions/${created.version_id}/test`,
    'POST', {parameters: {currency: 'EUR'}});
  assert.equal(bad.ok, false);
  const usage = await api(`/api/skills/${created.id}/usage?version_id=${created.version_id}`);
  assert.deepEqual(usage.items, []);
  const exportPath = path.join(out, 'skill-export.zip');
  const exported = await fetch(base + `/api/skills/${created.id}/versions/${created.version_id}/export`,
    {headers: {Authorization: 'Bearer ' + fixture.owner_token}});
  assert.equal(exported.status, 200);
  fs.writeFileSync(exportPath, Buffer.from(await exported.arrayBuffer()));
  const zip = inspectZip(exportPath);
  assert.ok(zip.names.includes('skill.json') && zip.names.includes('SKILL.md'));
  assert.ok(zip.names.includes('files/scripts/check.py'));

  const browser = await chromium.launch({
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE,
    args: ['--disable-features=LocalNetworkAccessChecks,PrivateNetworkAccessChecks,BlockInsecurePrivateNetworkRequests'],
  });
  const errors = [];
  try {
    const page = await browser.newPage({viewport: {width: 1440, height: 1000}, acceptDownloads: true});
    page.setDefaultTimeout(60000);
    page.on('pageerror', e => errors.push(e.message));
    await page.goto(base + '/');
    await page.fill('#login-token', fixture.owner_token);
    await page.click('#login-form button');
    await page.waitForSelector('#app:not(.hidden)');

    // Create a package through the console.
    await page.goto(base + '/#/skills');
    await page.waitForSelector('#sk-name');
    await page.fill('#sk-name', 'skill-ui-' + stamp);
    await page.fill('#sk-desc', 'ui package');
    await page.fill('#sk-instructions', 'Step 1: inspect the attached script.');
    await page.locator('#sk-files').setInputFiles([
      {name: 'run.py', mimeType: 'text/x-python', buffer: Buffer.from('print(2)')},
    ]);
    await page.click('#sk-create');
    await page.waitForSelector('text=新版本');
    await page.screenshot({path: path.join(out, 'skill-detail.png'), fullPage: true});
    // Publish v2 with a parameter contract.
    await page.fill('#skv-instructions', 'Step 2: inspect twice.');
    await page.fill('#skv-parameters', JSON.stringify(parameters, null, 2));
    await page.click('#skv-create');
    await page.waitForSelector('text=v2');
    const id = page.url().split('/').pop();
    // Test modal: valid then invalid.
    await page.locator('[data-skv-test]').first().click();
    await page.waitForSelector('#sk-test-run');
    await page.click('#sk-test-run');
    await page.locator('#sk-test-result').locator('text=通过').waitFor({state: 'visible'});
    await page.evaluate(() => { document.querySelector('#modal-root').innerHTML = ''; });
    // Diff modal for v2.
    await page.locator('[data-skv-diff]').first().click();
    await page.waitForSelector('text=对比');
    await page.screenshot({path: path.join(out, 'skill-diff.png'), fullPage: true});
    await page.evaluate(() => { document.querySelector('#modal-root').innerHTML = ''; });
    // Export download.
    const [download] = await Promise.all([
      page.waitForEvent('download'),
      page.locator('[data-skv-export]').first().click(),
    ]);
    const saved = await download.path();
    assert.ok(inspectZip(saved).names.includes('skill.json'));
    await page.screenshot({path: path.join(out, 'skill-list.png'), fullPage: true});

    // Import a ZIP as a new skill from the list page.
    const importZip = path.join(out, 'skill-import.zip');
    execFileSync('python3', ['-c', `
import json, zipfile
with zipfile.ZipFile(${JSON.stringify(importZip)}, 'w') as z:
    z.writestr('skill.json', json.dumps({'name': 'skill-import-${stamp}',
        'description': 'imported', 'instructions': 'Imported instructions',
        'parameters': {'type': 'object', 'properties': {}}}, ensure_ascii=False))
    z.writestr('SKILL.md', 'Imported instructions')
    z.writestr('files/extra.txt', 'extra resource')
`]);
    await page.goto(base + '/#/skills');
    await page.waitForSelector('#sk-zip', {state: 'attached'});
    await page.locator('#sk-zip').setInputFiles(importZip);
    await page.waitForSelector('text=新版本');
    await page.screenshot({path: path.join(out, 'skill-imported.png'), fullPage: true});
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({api_skill: created.id, ui_skill: id,
      files: detail.files.length, diff_removed: diff.files_removed,
      exported: zip.names.length, browser_errors: 0}));
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
