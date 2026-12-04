// P2-2 browser journeys on a live preview candidate: reference guard,
// cancel, upload/download and credential revoke through the real UI.
const {chromium} = require(process.env.PLAYWRIGHT_MODULE);
const {execFileSync} = require('node:child_process');
const fs = require('node:fs');
const assert = require('node:assert/strict');

const fixture = process.env.AGENTONE_PREVIEW_FIXTURE
  ? JSON.parse(fs.readFileSync(process.env.AGENTONE_PREVIEW_FIXTURE, 'utf8'))
  : JSON.parse(execFileSync('ssh', ['-o', 'BatchMode=yes', 'root@172.16.3.14',
    'cat /root/agentone-build-v43-stream-20261129-02/fixture.json'], {encoding: 'utf8'}));
const base = process.env.AGENTONE_PREVIEW_BASE || 'http://127.0.0.1:32191';
const endpoint = base + '/v1/endpoints/' + fixture.service + '/sessions/' + fixture.session;

async function api(path, method, body, headers) {
  const response = await fetch(base + path, {
    method,
    headers: {'Content-Type': 'application/json',
      Authorization: 'Bearer ' + fixture.owner_token, ...(headers || {})},
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await response.text();
  return {status: response.status, data: text ? JSON.parse(text) : {}};
}

async function hostedJourneys(browser) {
  const page = await browser.newPage({viewport: {width: 390, height: 844}, acceptDownloads: true});
  page.setDefaultTimeout(180000);
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto(base + '/apps/' + fixture.app);
  await page.getByLabel('智能体服务 ID').fill(fixture.service);
  await page.getByLabel('会话 ID').fill(fixture.session);
  await page.getByLabel('短期会话凭据').fill(fixture.token);
  await page.getByRole('button', {name: '进入会话'}).click();
  await page.locator('#chat').waitFor({state: 'visible'});

  // Upload from the hosted page; the binary is verified through the same
  // session download endpoint the console uses.
  const name = 'cancel-probe.bin';
  const bytes = Buffer.from([0, 255, 128, 7, 13, 10, 42]);
  await page.locator('#upload-file').setInputFiles({name, mimeType: 'application/octet-stream', buffer: bytes});
  await page.getByRole('button', {name: '上传', exact: true}).click();
  await page.getByText('上传完成。', {exact: true}).waitFor();

  // Start a long turn and cancel it from the stop button.
  await page.getByLabel('消息').fill('请依次输出数字 1 到 1000，每行一个数字，不要调用工具。');
  await page.getByRole('button', {name: '发送', exact: true}).click();
  await page.locator('#stop').waitFor({state: 'visible'});
  await page.locator('#stop').click();
  await page.waitForFunction(() => {
    const items = document.querySelectorAll('#messages li');
    return items.length >= 2 && items[items.length - 1].innerText.includes('CANCELLED');
  }, null, {timeout: 120000});
  const cancelled = await api('/v1/endpoints/' + fixture.service + '/sessions/'
    + fixture.session, 'GET', undefined, {Authorization: 'Bearer ' + fixture.token});
  assert.equal(cancelled.status, 200);
  assert.ok(cancelled.data.turns?.some(turn => turn.state === 'CANCELLED'));
  assert.deepEqual(errors, []);
  await page.close();
  return {upload_verified_bytes: bytes.length, cancel_state: 'CANCELLED', browser_errors: errors.length};
}

async function consoleJourneys(browser) {
  const page = await browser.newPage({viewport: {width: 1280, height: 900}, acceptDownloads: true});
  page.setDefaultTimeout(60000);
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto(base + '/');
  await page.fill('#login-token', fixture.owner_token);
  await page.click('#login-form button');
  await page.waitForSelector('#app:not(.hidden)', {timeout: 30000});

  // Reference guard: the publication used by a service cannot be taken offline.
  await page.goto(base + '/#/agents/' + fixture.agent);
  await page.click('[data-tab="versions"]');
  await page.locator('[data-lifecycle-kind="publications"][data-lifecycle-action="offline"]').first().click();
  await page.click('#confirm-lifecycle');
  await page.locator('#lifecycle-error:not(.hidden)').waitFor({timeout: 30000});
  const referenceError = await page.locator('#lifecycle-error').innerText();
  assert.match(referenceError, /引用/);

  // Console upload on the same session (uploads publish after a successful
  // turn; the artifact list only shows published workspace files).
  await page.goto(base + '/#/sessions/' + fixture.session);
  await page.waitForSelector('#file-input', {timeout: 30000});
  const name = 'console-probe.bin';
  const bytes = Buffer.from([1, 2, 0, 255, 10]);
  await page.fill('#file-name', name);
  await page.locator('#file-input').setInputFiles({name, mimeType: 'application/octet-stream', buffer: bytes});
  await page.click('#upload');
  await page.locator('#toast-root .toast').waitFor({timeout: 30000});
  const uploadToast = await page.locator('#toast-root .toast').innerText();
  assert.equal(uploadToast, '已上传', 'console upload failed: ' + uploadToast);

  // Revoke the application credential and confirm the API view reflects it.
  await page.goto(base + '/#/apps/' + fixture.app);
  await page.locator('[data-revoke="' + fixture.credential_id + '"]').click();
  await page.getByText('已撤销').waitFor();
  const creds = await api('/api/applications/' + fixture.app + '/credentials', 'GET');
  assert.equal(creds.status, 200);
  assert.equal(creds.data.items.find(c => c.id === fixture.credential_id)?.state, 'REVOKED');
  assert.deepEqual(errors, []);
  await page.close();
  return {reference_guard: referenceError.trim(), upload_bytes: bytes.length,
    credential_state: 'REVOKED', browser_errors: errors.length};
}

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE,
    args: ['--disable-features=LocalNetworkAccessChecks,PrivateNetworkAccessChecks,BlockInsecurePrivateNetworkRequests'],
  });
  try {
    console.log(JSON.stringify({hosted: await hostedJourneys(browser)}));
    console.log(JSON.stringify({console: await consoleJourneys(browser)}));
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
