// Explicit live-preview regression using a node-private synthetic fixture.
const {chromium} = require(process.env.PLAYWRIGHT_MODULE);
const {execFileSync} = require('node:child_process');
const assert = require('node:assert/strict');
const fixture = process.env.AGENTONE_PREVIEW_FIXTURE
  ? JSON.parse(require('node:fs').readFileSync(process.env.AGENTONE_PREVIEW_FIXTURE, 'utf8'))
  : JSON.parse(execFileSync('ssh', ['-o', 'BatchMode=yes', 'root@172.16.3.14',
    'cat /root/agentone-build-v43-stream-20261129-02/fixture.json'], {encoding: 'utf8'}));
const base = process.env.AGENTONE_PREVIEW_BASE || 'http://127.0.0.1:32191';
(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE,
    // Headless Chrome otherwise blocks cross-origin loopback widget loads.
    args: ['--disable-features=LocalNetworkAccessChecks,PrivateNetworkAccessChecks,BlockInsecurePrivateNetworkRequests'],
  });
  try {
    const page = await browser.newPage({viewport: {width: 390, height: 844}});
    page.setDefaultTimeout(120000);
    // The host page origin must be allowed by the application profile before
    // the widget is mounted; a fresh fixture only allows its creation origin.
    const allowed = await fetch(base + '/api/applications/' + fixture.app + '/ui', {
      method: 'PUT', headers: {Authorization: 'Bearer ' + fixture.owner_token,
        'Content-Type': 'application/json'},
      body: JSON.stringify({title: 'PoC stream probe', allowed_origins: ['http://localhost:32192'],
        features: {streaming: true}}),
    });
    assert.equal(allowed.status, 200);
    await page.context().grantPermissions(['local-network-access'], {origin: 'http://localhost:32192'});
    const errors = [];
    const cursors = [];
    let opened = 0;
    page.on('pageerror', error => errors.push(error.message));
    page.on('request', request => {
      if (request.url().endsWith('/events')) cursors.push(request.headers()['last-event-id']);
    });
    page.on('response', response => {
      if (response.url().endsWith('/events') && response.status() === 200) opened++;
    });
    await page.route('http://localhost:32192/**', route => route.fulfill({
      contentType: 'text/html',
      body: '<div id="mount"></div><script src="' + base + '/experience/widget.js"></script>'
        + '<script>AgentOne.mount(document.querySelector("#mount"),{app:'
        + JSON.stringify(fixture.app) + ',getSession:async()=>('
        + JSON.stringify({service: fixture.service, session: fixture.session, token: fixture.widget_token})
        + ')})</script>',
    }));
    await page.goto('http://localhost:32192');
    const chat = page.frameLocator('#mount iframe');
    await chat.locator('#chat').waitFor({state: 'visible'});
    await chat.getByLabel('消息').fill('请依次输出数字1到100，每行一个数字，不要调用工具。');
    await chat.getByRole('button', {name: '发送', exact: true}).click();
    await chat.locator('#stop').waitFor({state: 'visible'});
    let partialSeen = false;
    const deadline = Date.now() + 120000;
    while (Date.now() < deadline && await chat.locator('#stop').isVisible()) {
      const text = await chat.locator('#messages li').last().innerText();
      if (!['Agent：RUNNING', 'Agent：QUEUED', 'Agent：RECOVERING'].includes(text)) partialSeen = true;
      await page.waitForTimeout(250);
    }
    assert.equal(await chat.locator('#stop').isVisible(), false);
    assert.match(await chat.locator('#messages li').last().innerText(), /100/);
    assert.ok(opened > 0);
    const reconnectDeadline = Date.now() + 30000;
    while (opened < 2 && Date.now() < reconnectDeadline) await page.waitForTimeout(250);
    assert.ok(opened >= 2);
    assert.ok(cursors.some(cursor => Number(cursor) > 0));
    const cross = await chat.locator('body').evaluate(async (_, {base, fixture}) => {
      const result = await fetch(base + '/v1/endpoints/' + fixture.service
        + '/sessions/00000000-0000-0000-0000-000000000000/events', {
          headers: {Authorization: 'Bearer ' + fixture.token, 'X-AgentOne-Widget-Origin': 'http://localhost:32192'},
        });
      return result.status;
    }, {base, fixture: {service: fixture.service, token: fixture.widget_token}});
    assert.equal(cross, 404);
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({widget_real_reply: true, sse_opened: opened,
      replay_cursor_sent: true, partial_seen_before_terminal: partialSeen,
      cross_session_rejected: true, browser_errors: errors.length}));
    const updateProfile = async streaming => {
      const response = await fetch(base + '/api/applications/' + fixture.app + '/ui', {
        method: 'PUT', headers: {Authorization: 'Bearer ' + fixture.owner_token,
          'Content-Type': 'application/json'},
        body: JSON.stringify({title: 'PoC stream probe', allowed_origins: ['http://localhost:32192'],
          features: {streaming}}),
      });
      assert.equal(response.status, 200);
    };
    await updateProfile(false);
    await page.waitForTimeout(2500);
    assert.equal(await chat.locator('#chat').isVisible(), true);
    await updateProfile(true);
    await page.reload();
    await chat.locator('#chat').waitFor({state: 'visible'});
    const revoke = await fetch(base + '/api/applications/' + fixture.app
      + '/credentials/' + fixture.credential_id, {
        method: 'DELETE', headers: {Authorization: 'Bearer ' + fixture.owner_token},
      });
    assert.equal(revoke.status, 200);
    await chat.getByText('凭据已失效，请重新获取。', {exact: true}).waitFor();
    assert.equal(await chat.locator('#chat').isVisible(), false);
    console.log(JSON.stringify({feature_off_keeps_chat: true, active_stream_revoked: true}));
    await page.close();
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
