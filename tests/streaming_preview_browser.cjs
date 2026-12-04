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
  const browser = await chromium.launch({executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE});
  try {
    const page = await browser.newPage({viewport: {width: 390, height: 844}});
    page.setDefaultTimeout(120000);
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
    await page.goto(base + '/apps/' + fixture.app);
    await page.getByLabel('智能体服务 ID').fill(fixture.service);
    await page.getByLabel('会话 ID').fill(fixture.session);
    await page.getByLabel('短期会话凭据').fill(fixture.token);
    await page.getByRole('button', {name: '进入会话'}).click();
    await page.locator('#chat').waitFor({state: 'visible'});
    await page.getByLabel('消息').fill('请依次输出数字1到100，每行一个数字，不要调用工具。');
    await page.getByRole('button', {name: '发送', exact: true}).click();
    await page.locator('#stop').waitFor({state: 'visible'});
    let partialSeen = false;
    const deadline = Date.now() + 120000;
    while (Date.now() < deadline && await page.locator('#stop').isVisible()) {
      const text = await page.locator('#messages li').last().innerText();
      if (!['Agent：RUNNING', 'Agent：QUEUED', 'Agent：RECOVERING'].includes(text)) partialSeen = true;
      await page.waitForTimeout(250);
    }
    assert.equal(await page.locator('#stop').isVisible(), false);
    assert.match(await page.locator('#messages li').last().innerText(), /100/);
    assert.ok(opened > 0);
    const reconnectDeadline = Date.now() + 30000;
    while (opened < 2 && Date.now() < reconnectDeadline) await page.waitForTimeout(250);
    assert.ok(opened >= 2);
    assert.ok(cursors.some(cursor => Number(cursor) > 0));
    const cross = await page.evaluate(async ({base, fixture}) => {
      const result = await fetch(base + '/v1/endpoints/' + fixture.service
        + '/sessions/00000000-0000-0000-0000-000000000000/events', {
          headers: {Authorization: 'Bearer ' + fixture.token},
        });
      return result.status;
    }, {base, fixture: {service: fixture.service, token: fixture.token}});
    assert.equal(cross, 404);
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({hosted_real_reply: true, sse_opened: opened,
      replay_cursor_sent: true, partial_seen_before_terminal: partialSeen,
      cross_session_rejected: true, browser_errors: errors.length}));
    await page.close();
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
