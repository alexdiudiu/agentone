// Explicit live-preview regression using a node-private synthetic fixture.
const {chromium} = require(process.env.PLAYWRIGHT_MODULE);
const {execFileSync} = require('node:child_process');
const {createHmac} = require('node:crypto');
const assert = require('node:assert/strict');
const fixture = process.env.AGENTONE_PREVIEW_FIXTURE
  ? JSON.parse(require('node:fs').readFileSync(process.env.AGENTONE_PREVIEW_FIXTURE, 'utf8'))
  : JSON.parse(execFileSync('ssh', ['-o', 'BatchMode=yes', 'root@172.16.3.14',
    'cat /root/agentone-build-v43-stream-20261129-02/fixture.json'], {encoding: 'utf8'}));
const base = process.env.AGENTONE_PREVIEW_BASE || 'http://127.0.0.1:32191';
const endpoint = '/v1/endpoints/' + fixture.service + '/sessions/' + fixture.session;
const bytes = Buffer.from([0, 255, 128, 0, 13, 10]);
async function verify(browser, embedded) {
  const page = await browser.newPage({viewport: {width: 390, height: 844}});
  page.setDefaultTimeout(20000);
  await page.context().grantPermissions(['local-network-access'], {origin: 'http://localhost:32192'});
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  try {
    let chat = page;
    if (embedded) {
      await page.route('http://localhost:32192/**', route => route.fulfill({
        contentType: 'text/html',
        body: '<div id="mount"></div><script src="' + base + '/experience/widget.js"></script>'
          + '<script>AgentOne.mount(document.querySelector("#mount"),{app:'
          + JSON.stringify(fixture.app) + ',getSession:async()=>('
          + JSON.stringify({service: fixture.service, session: fixture.session, token: fixture.widget_token})
          + ')})</script>',
      }));
      await page.goto('http://localhost:32192');
      chat = page.frameLocator('#mount iframe');
    } else {
      await page.goto(base + '/apps/' + fixture.app);
      await page.getByLabel('智能体服务 ID').fill(fixture.service);
      await page.getByLabel('会话 ID').fill(fixture.session);
      await page.getByLabel('短期会话凭据').fill(fixture.token);
      await page.getByRole('button', {name: '进入会话'}).click();
    }
    await chat.locator('#upload').waitFor({state: 'visible'});
    const name = embedded ? 'widget-probe.bin' : 'hosted-probe.bin';
    const upload = async buffer => {
      await chat.locator('#upload-file').setInputFiles({
        name, mimeType: 'application/octet-stream', buffer,
      });
      const response = page.waitForResponse(response =>
        response.url().endsWith(endpoint + '/files') && response.request().method() === 'POST');
      await chat.getByRole('button', {name: '上传', exact: true}).click();
      return response;
    };
    const first = await upload(bytes);
    assert.equal(first.status(), 200);
    const firstMeta = await first.json();
    await chat.getByText('上传完成。', {exact: true}).waitFor();
    const retry = await upload(bytes);
    assert.equal(retry.status(), 200);
    assert.equal((await retry.json()).version, firstMeta.version);
    await chat.getByText('上传完成。', {exact: true}).waitFor();
    const conflict = await upload(Buffer.from('different bytes'));
    assert.equal(conflict.status(), 409);
    await chat.getByText('同名文件已存在，请修改保存文件名。', {exact: true}).waitFor();
    const stamp = String(Math.floor(Date.now() / 1000));
    const signature = createHmac('sha256', fixture.application_token)
      .update(fixture.app + ':alice:' + stamp).digest('hex');
    const data = await fetch(base + endpoint + '/files/' + name, {headers: {
      Authorization: 'Bearer ' + fixture.application_token,
      'X-AgentOne-End-User': 'alice', 'X-AgentOne-Timestamp': stamp,
      'X-AgentOne-Signature': signature,
    }});
    assert.equal(data.status, 200);
    assert.deepEqual(Buffer.from(await data.arrayBuffer()), bytes);
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({mode: embedded ? 'widget' : 'hosted', binary_exact: true,
      retry_same_version: true, changed_name_conflict: true, browser_errors: 0}));
  } finally {
    await page.close();
  }
}
(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE,
    // Headless Chrome otherwise blocks cross-origin loopback widget loads.
    args: ['--disable-features=LocalNetworkAccessChecks,PrivateNetworkAccessChecks,BlockInsecurePrivateNetworkRequests'],
  });
  try {
    await verify(browser, false);
    await verify(browser, true);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
