// v48 image catalog acceptance: real API setup, then real console UI.
const {chromium} = require(process.env.PLAYWRIGHT_MODULE);
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');

const fixture = JSON.parse(fs.readFileSync(process.env.AGENTONE_PREVIEW_FIXTURE, 'utf8'));
const base = process.env.AGENTONE_PREVIEW_BASE || 'http://127.0.0.1:32191';
const out = process.env.AGENTONE_EVIDENCE_DIR || 'evidence/v48';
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

(async () => {
  const repoName = 'v48-browser-' + Date.now().toString(36).slice(-5);
  const repo = await api('/api/images/repositories', 'POST', {
    name: repoName, runtime_kinds: ['container'], quota_bytes: 2 * 1024 ** 3,
  });
  const digest = 'sha256:' + 'c'.repeat(64);
  const version = await api(`/api/images/repositories/${repo.id}/versions`, 'POST', {
    digest, size_bytes: 1024 * 1024, runtime_kind: 'container', source: 'upload',
  });
  await api(`/api/images/versions/${version.id}/scan`, 'POST', {
    passed: true, summary: {critical: 0}, sbom: {packages: 1}});
  await api(`/api/images/versions/${version.id}/decide`, 'POST', {action: 'approve'});
  const detail = await api(`/api/images/repositories/${repo.id}`);
  assert.equal(detail.approved_count, 1);
  assert.equal(detail.version_count, 1);
  const deployable = await api('/api/images/deployable');
  assert.equal(deployable.deploy_enabled, false);
  assert.ok(deployable.items.some(v => v.digest === digest));

  const browser = await chromium.launch({
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE,
    args: ['--disable-features=LocalNetworkAccessChecks,PrivateNetworkAccessChecks,BlockInsecurePrivateNetworkRequests'],
  });
  try {
    const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
    page.setDefaultTimeout(30000);
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.goto(base + '/');
    await page.fill('#login-token', fixture.owner_token);
    await page.click('#login-form button');
    await page.waitForSelector('#app:not(.hidden)');
    await page.goto(base + '/#/images');
    await page.waitForSelector('text=' + repoName);
    await page.screenshot({path: path.join(out, 'images-list.png'), fullPage: true});
    await page.locator('[data-image-open]').first().click();
    await page.waitForSelector('text=推送指引');
    const text = await page.textContent('body');
    assert.ok(text.includes('APPROVED'));
    assert.ok(text.includes('未引用'));
    assert.ok(text.includes(repo.namespace));
    await page.screenshot({path: path.join(out, 'images-detail.png'), fullPage: true});
    // Issue a push account from the UI and capture the one-time modal.
    await page.click('#acct-create');
    await page.waitForSelector('text=推送账号（只显示一次）');
    await page.screenshot({path: path.join(out, 'images-account-modal.png'), fullPage: true});
    await page.evaluate(() => { document.querySelector('#modal-root').innerHTML = ''; });

    await page.goto(base + '/#/agents/' + fixture.agent);
    await page.waitForSelector('#mode');
    await page.selectOption('#mode', 'byo_image');
    await page.click('[data-tab="runtime"]');
    await page.waitForSelector('#image-version', {state: 'visible'});
    const options = await page.locator('#image-version option').allInnerTexts();
    assert.ok(options.some(t => t.includes(repoName)), options.join('|'));
    const hint = await page.locator('#image-hint').innerText();
    assert.match(hint, /节点拉取通道尚未启用/);
    await page.screenshot({path: path.join(out, 'agent-image-picker.png'), fullPage: true});
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({repo: repo.namespace, approved: detail.approved_count,
      deploy_enabled: false, picker_options: options.length, browser_errors: errors.length}));
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
