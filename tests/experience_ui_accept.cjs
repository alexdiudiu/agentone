// Run with playwright-core and a local Chromium. All HTTP traffic is intercepted.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || 'playwright-core');

const platform = 'https://agentone.test';
const host = 'https://customer.test';
const id = number => '00000000-0000-0000-0000-' + String(number).padStart(12, '0');
const [app, service, session, turn] = [1, 2, 3, 4].map(id);
const endpoint = platform + '/v1/endpoints/' + service + '/sessions/' + session;
const appPath = '/apps/' + app;
const sample = '<img src="/fixture.png"> 退款政策';
const asset = name => fs.readFileSync(path.join(__dirname, '../agentone/web/experience', name), 'utf8');

async function verify(browser, embedded) {
  const page = await browser.newPage({viewport: {width: 390, height: 844}});
  page.setDefaultTimeout(5000);
  const token = (embedded ? 'aow_' : 'aou_') + 'A'.repeat(43);
  const errors = [];
  const writes = [];
  let state;
  page.on('pageerror', error => errors.push(error.message));
  try {
    await page.route('**/*', async route => {
      const request = route.request();
      const url = request.url();
      const send = (body, contentType, headers) => route.fulfill({body, contentType, headers});
      if (url === host + '/') {
        return send('<div id="mount"></div><script src="' + platform + '/experience/widget.js"></script>'
          + '<script>AgentOne.mount(document.querySelector("#mount"),'
          + '{app:' + JSON.stringify(app) + ',getSession:async()=>('
          + JSON.stringify({service, session, token}) + ')})</script>', 'text/html');
      }
      if (url === platform + appPath + (embedded ? '/widget' : '')) {
        const html = asset('index.html');
        return send(embedded ? html.replace('<body>', "<body data-widget-origins='[\"" + host + "\"]'>") : html,
          'text/html', {'content-security-policy': "default-src 'none'; script-src 'self'; style-src 'self'; "
            + "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors " + (embedded ? host : "'none'")});
      }
      for (const [file, mime] of [['client.js', 'text/javascript'], ['widget.js', 'text/javascript'], ['client.css', 'text/css']]) {
        if (url === platform + '/experience/' + file) return send(asset(file), mime);
      }
      const headers = request.headers();
      if (headers.authorization !== 'Bearer ' + token
          || headers['x-agentone-widget-origin'] !== (embedded ? host : undefined)) {
        errors.push('Unexpected request or authentication headers for ' + url);
        return route.abort();
      }
      if (request.method() === 'POST' && url === endpoint + '/files') {
        const payload = request.postDataJSON();
        assert.equal(payload.name, 'probe.bin');
        assert.deepEqual(Buffer.from(payload.content_b64, 'base64'), Buffer.from([0, 255, 0, 128]));
        writes.push('upload');
        return route.fulfill({json: {name: payload.name, bytes: 4, version: 1}});
      }
      if (request.method() === 'POST' && url === endpoint + '/turns'
          && request.postDataJSON()?.input === '请解释退款政策' && !state) {
        writes.push('send');
        state = 'RUNNING';
        return route.fulfill({json: {id: turn}});
      }
      if (request.method() === 'POST' && url === endpoint + '/turns/' + turn + '/cancel'
          && state === 'RUNNING') {
        writes.push('cancel');
        state = 'CANCELLED';
        return route.fulfill({json: {state}});
      }
      if (request.method() === 'GET' && url === endpoint + '/events') {
        const body = state === 'RUNNING'
          ? 'id: 1\nevent: execution\ndata: ' + JSON.stringify({
            id: 1, turn_id: turn, stage: 'model_text_delta', text: '分片回复',
          }) + '\n\n' : ': fixture\n\n';
        return send(body, 'text/event-stream');
      }
      if (request.method() === 'GET' && url === endpoint) {
        return route.fulfill({json: {
          session: {application_id: app},
          profile: {title: '客服应用', streaming: true, uploads: true},
          turns: [
            {input: '如何退款？', state: 'SUCCEEDED', assistant_message: '请查看退款政策。',
              sources: [{title: sample, version: 2, paragraph: 3}]},
            ...(state ? [{id: turn, input: '请解释退款政策', state}] : []),
          ],
        }});
      }
      errors.push('Unexpected endpoint ' + url);
      return route.abort();
    });

    await page.goto(embedded ? host : platform + appPath);
    let chat = page;
    if (embedded) {
      const frame = await page.locator('#mount iframe').elementHandle();
      chat = await frame.contentFrame();
      assert.ok(chat);
    }
    if (!embedded) {
      await chat.getByLabel('智能体服务 ID').fill(service);
      await chat.getByLabel('会话 ID').fill(session);
      await chat.getByLabel('短期会话凭据').fill(token);
      await chat.getByRole('button', {name: '进入会话'}).click();
    }
    await chat.getByText(sample + ' · v2 · 第 3 段', {exact: false}).waitFor();
    if (!embedded) assert.equal(await chat.locator('#token').inputValue(), '');
    assert.equal(await chat.locator('#messages img').count(), 0);
    assert.equal(await chat.locator('#stop').isVisible(), false);
    await chat.locator('#upload-file').setInputFiles({
      name: 'probe.bin', mimeType: 'application/octet-stream', buffer: Buffer.from([0, 255, 0, 128]),
    });
    await chat.getByRole('button', {name: '上传', exact: true}).click();
    await chat.getByText('上传完成。', {exact: true}).waitFor();
    await chat.locator('#upload-file').setInputFiles({
      name: 'oversize.bin', mimeType: 'application/octet-stream', buffer: Buffer.alloc(524289),
    });
    await chat.getByRole('button', {name: '上传', exact: true}).click();
    await chat.getByText('请选择不超过 512 KiB 的文件。', {exact: true}).waitFor();
    assert.deepEqual(writes, ['upload']);
    await chat.getByLabel('消息').fill('请解释退款政策');
    const send = chat.getByRole('button', {name: '发送'});
    await send.click();
    const stop = chat.locator('#stop');
    await stop.waitFor({state: 'visible'});
    assert.equal(await send.isDisabled(), true);
    await chat.getByText('Agent：分片回复', {exact: true}).waitFor();
    await stop.click();
    await chat.getByText('Agent：CANCELLED', {exact: true}).waitFor();
    await stop.waitFor({state: 'hidden'});
    assert.equal(await send.isEnabled(), true);
    assert.deepEqual(writes, ['upload', 'send', 'cancel']);
    assert.deepEqual(errors, []);
    console.log((embedded ? 'Widget' : '托管页') + ' 390px：引用、发送、取消通过');
  } catch (error) {
    console.error({errors, frames: await Promise.all(page.frames().map(async frame => ({
      url: frame.url(), status: await frame.locator('body').innerText({timeout: 1000}).catch(() => ''),
    })))});
    throw error;
  } finally {
    await page.close();
  }
}

(async () => {
  const browser = await chromium.launch({executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE});
  try {
    await verify(browser, false);
    await verify(browser, true);
  } finally {
    await browser.close();
  }
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
