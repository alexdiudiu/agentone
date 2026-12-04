// v52 governance acceptance: quotas, ops overview, notification channel.
const {chromium} = require(process.env.PLAYWRIGHT_MODULE);
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');

const fixture = JSON.parse(fs.readFileSync(process.env.AGENTONE_PREVIEW_FIXTURE, 'utf8'));
const base = process.env.AGENTONE_PREVIEW_BASE || 'http://127.0.0.1:32191';
const out = process.env.AGENTONE_EVIDENCE_DIR || 'evidence/v52';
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

const remote = (...args) =>
  require('node:child_process').execFileSync('ssh',
    ['-o', 'BatchMode=yes', 'root@172.16.3.14', ...args], {encoding: 'utf8'});

(async () => {
  const quotas = await api('/api/quotas');
  assert.ok(quotas.items.some(item => item.key === 'agents'));
  const updated = await api('/api/quotas', 'POST', {updates: {agents: 7, turns_per_session: 5}});
  const agentQuota = updated.items.find(item => item.key === 'agents');
  assert.equal(agentQuota.limit, 7);
  assert.equal(agentQuota.override, true);
  const ops = await api('/api/ops/overview');
  assert.ok('jobs' in ops && 'failed' in ops && 'pool' in ops);

  const channel = await api('/api/notifications', 'POST', {
    url: 'http://172.16.3.14:8100/hook', events: ['approval'],
    secret: 'test-secret',
  });
  assert.equal(channel.has_secret, true);
  const tested = await api(`/api/notifications/${channel.id}/test`, 'POST', {});
  assert.equal(tested.delivered, true);
  const receiver = remote('cat', '/root/notify_received.log');
  assert.ok(receiver.includes('sha256='), receiver.slice(-200));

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
    await page.goto(base + '/#/usage');
    await page.waitForSelector('text=配额');
    const quotaInput = page.locator('[data-quota="agents"]');
    await quotaInput.fill('6');
    await page.click('#quota-save');
    await page.locator('#toast-root .toast').waitFor();
    await page.reload();
    await page.waitForSelector('[data-quota="agents"]');
    assert.equal(await page.locator('[data-quota="agents"]').inputValue(), '6');
    await page.fill('#note-url', 'http://172.16.3.14:8100/hook2');
    await page.fill('#note-secret', 'ui-secret');
    await page.click('#note-create');
    await page.locator('#toast-root .toast').waitFor();
    await page.reload();
    await page.waitForSelector('text=hook2');
    await page.locator('[data-note-test]').first().click();
    await page.locator('#toast-root .toast').waitFor();
    await page.screenshot({path: path.join(out, 'usage-governance.png'), fullPage: true});
    await page.locator('[data-note-del]').first().click();
    await page.locator('#toast-root .toast').waitFor();
    const remaining = await api('/api/notifications');
    assert.ok(remaining.items.some(item => item.id === channel.id));
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({quota: 6, ops_jobs: Object.keys(ops.jobs).length,
      notification_delivered: true, signature_logged: true,
      browser_errors: 0}));
  } finally {
    await browser.close();
    await api(`/api/notifications/${channel.id}/delete`, 'POST', {}).catch(() => {});
  }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
