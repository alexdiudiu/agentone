// v54 acceptance: detail-page tabs render and switch on preview.
const {chromium} = require(process.env.PLAYWRIGHT_MODULE);
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');

const base = process.env.AGENTONE_PREVIEW_BASE || 'http://127.0.0.1:30091';
const token = process.env.AGENTONE_PREVIEW_TOKEN;
if (!token) throw new Error('AGENTONE_PREVIEW_TOKEN missing');
const out = process.env.AGENTONE_EVIDENCE_DIR || 'evidence/v54/detail-tabs';
fs.mkdirSync(out, {recursive: true});

async function api(uri, method = 'GET', body) {
  const response = await fetch(base + uri, {
    method,
    headers: {'Content-Type': 'application/json', Authorization: 'Bearer ' + token},
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await response.text();
  if (!response.ok) throw new Error(`${method} ${uri} -> ${response.status} ${text}`);
  return text ? JSON.parse(text) : {};
}

(async () => {
  const stamp = Date.now().toString(36);
  const repo = await api('/api/images/repositories', 'POST', {
    name: 'tabs-' + stamp, runtime_kinds: ['container'], quota_bytes: 1024 ** 3});
  const skill = await api('/api/skills/package', 'POST', {
    name: 'tabs-' + stamp, description: 'tab check', instructions: 'Do nothing.',
    parameters: {}, files: []});
  const knowledge = await api('/api/knowledge/bases', 'POST', {
    name: 'tabs-' + stamp, chunk_size: 600, chunk_overlap: 80});
  const service = (await api('/api/deployments')).items[0];
  assert(knowledge && service, 'preview needs a knowledge base and a service');

  const browser = await chromium.launch({headless: true});
  const page = await browser.newPage({viewport: {width: 1440, height: 960}});
  const errors = [];
  page.on('pageerror', error => errors.push(String(error)));
  page.on('console', message => {
    if (message.type() === 'error') errors.push(message.text());
  });
  await page.addInitScript(value => {
    sessionStorage.setItem('agentone_console_token', value);
  }, token);

  async function check(hash, labels, switchLabel, file) {
    await page.goto(base + '/#' + hash, {waitUntil: 'networkidle'});
    await page.waitForSelector('.detail-tabs [role=tab]');
    const actual = await page.locator('.detail-tabs [role=tab]').allTextContents();
    assert.deepEqual(actual, labels, `${hash} tabs: ${actual}`);
    const other = page.locator('.detail-tabs [role=tab]', {hasText: switchLabel});
    await other.click();
    await page.waitForTimeout(150);
    const visible = await page.locator('.detail-panel:not([hidden])').count();
    assert.equal(visible, 1, `${hash} visible panels`);
    const active = await page.locator('.detail-tabs .tab.active').textContent();
    assert.equal(active.trim(), switchLabel);
    await page.screenshot({path: path.join(out, file), fullPage: true});
    return actual;
  }

  const result = {};
  result.knowledge = await check('/knowledge/' + knowledge.id,
    ['配置', '文档', '检索调试'], '文档', 'knowledge-tabs.png');
  result.service = await check('/services/' + service.id,
    ['概览', '修订与入口', '运行实例'], '修订与入口', 'service-tabs.png');
  result.image = await check('/images/' + repo.id,
    ['概览', '版本', '凭据', '导出'], '版本', 'image-tabs.png');
  result.skill = await check('/skills/' + skill.id,
    ['发布新版本', '版本与证据'], '版本与证据', 'skill-tabs.png');
  await browser.close();
  assert.deepEqual(errors, [], errors.join('\n'));

  await api(`/api/images/repositories/${repo.id}/state`, 'POST', {action: 'offline'});
  await api(`/api/images/repositories/${repo.id}/state`, 'POST', {action: 'delete'});
  await api(`/api/skills/${skill.id}/lifecycle`, 'POST', {action: 'offline'});
  await api(`/api/skills/${skill.id}/lifecycle`, 'POST', {action: 'delete'});
  await api(`/api/knowledge/bases/${knowledge.id}/delete`, 'POST', {});
  console.log(JSON.stringify({result, evidence: out}));
})().catch(async error => {
  console.error(error.stack || error);
  process.exit(1);
});
