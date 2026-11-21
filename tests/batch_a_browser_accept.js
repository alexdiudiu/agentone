#!/usr/bin/env node
/* Batch A real-browser acceptance: two developer roles + mobile main flow.
 * Requires Playwright and a running Batch A console.  Admin token is read
 * from AGENTONE_ADMIN_TOKEN and never printed.
 */
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const base = (process.env.AGENTONE_BASE_URL || 'http://172.16.3.14:30088').replace(/\/$/, '');
const adminToken = process.env.AGENTONE_ADMIN_TOKEN || '';
const outDir = process.env.AGENTONE_EVIDENCE_DIR || 'evidence/batch-a/2026-11-21';
const csv = process.env.AGENTONE_CSV || 'name,amount\nA,10\nB,20\nC,30\n';
const chrome = process.env.AGENTONE_CHROME ||
  '/Users/sonelu/Library/Caches/ms-playwright/chromium-1223/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing';
const suffix = Date.now().toString(36);

if (!adminToken) { console.error('AGENTONE_ADMIN_TOKEN required'); process.exit(2); }
fs.mkdirSync(outDir, { recursive: true });
const steps = [];
function step(name, detail) {
  steps.push({ name, detail: detail || {}, at: new Date().toISOString() });
  console.log('PASS', name);
}
async function api(method, p, body, token) {
  const r = await fetch(base + p, {
    method,
    headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + token },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await r.text();
  let data; try { data = JSON.parse(text); } catch (e) { data = { raw: text }; }
  if (!r.ok) throw new Error(`${method} ${p} -> ${r.status} ${JSON.stringify(data)}`);
  return data;
}
async function login(page, token) {
  await page.goto(base, { waitUntil: 'networkidle' });
  await page.fill('#token', token);
  await page.click('button:has-text("登录")');
  await page.waitForSelector('#app:not(.hidden)', { timeout: 20000 });
}
async function tab(page, name) { await page.click(`.tabs button:has-text("${name}")`); }
async function createAgent(page, name, runtime) {
  await tab(page, 'Agents');
  await page.fill('#aname', name);
  await page.selectOption('#akind', runtime);
  await page.click('button:has-text("创建 Agent")');
  const row = page.locator('#agents tr', { hasText: name });
  await row.getByRole('button', { name: '编辑' }).click();
  await page.waitForSelector('#editor:not(.hidden)');
}
async function saveAndDeploy(page, service) {
  await page.selectOption('#mode', 'configured');
  await page.fill('#system', 'You are a CSV analyst. Use summarize_csv for exact facts; answer in concise Chinese and write report.md. Never overwrite or delete input files.');
  await page.click('button:has-text("保存草稿")');
  await page.click('button:has-text("发布为不可变版本")');
  await page.waitForFunction(() => document.querySelectorAll('#versions tr').length > 0);
  await page.locator('#versions tr').filter({ hasNotText: '调试' }).last()
    .getByRole('button', { name: '发布' }).click();
  await page.waitForFunction(() => document.querySelectorAll('#publications tr').length > 0);
  await page.locator('#publications tr').last().getByRole('button', { name: '用于部署' }).click();
  await page.fill('#dname', service);
  await page.click('button:has-text("部署所选发布")');
  await page.waitForFunction(() => document.querySelector('#endpoint-token').textContent.includes('Endpoint token'));
}
async function newSession(page, agentName, service) {
  await tab(page, 'Agents');
  await page.locator('#agents tr', { hasText: agentName }).getByRole('button', { name: '编辑' }).click();
  await page.waitForSelector('#editor:not(.hidden)');
  await page.locator('#deployments tr', { hasText: service }).getByRole('button', { name: '新会话' }).click();
  await page.waitForSelector('#session-view:not(.hidden)');
}
async function uploadCsv(page) {
  await page.fill('#file-name', 'data.csv');
  await page.setInputFiles('#file-input', { name: 'data.csv', mimeType: 'text/csv', buffer: Buffer.from(csv) });
  await page.click('button:has-text("上传")');
  await page.waitForFunction(() => document.querySelector('#files').textContent.includes('data.csv'));
}
async function sendTurn(page, text) {
  const before = await page.locator('#turns .card').count();
  await page.fill('#turn-input', text);
  await page.click('button:has-text("发送")');
  await page.waitForFunction((n) => {
    const cards = [...document.querySelectorAll('#turns .card')];
    return cards.length > n && /SUCCEEDED|FAILED|CANCELLED/.test(cards[cards.length - 1].textContent);
  }, before, { timeout: 900000 });
  const last = page.locator('#turns .card').last();
  const textContent = await last.textContent();
  if (!textContent.includes('SUCCEEDED')) throw new Error('turn did not succeed: ' + textContent.slice(0, 200));
}
async function downloadReport(page, name) {
  const row = page.locator('#files tr', { hasText: 'report.md' });
  const [download] = await Promise.all([
    page.waitForEvent('download', { timeout: 30000 }),
    row.getByRole('button', { name: '下载' }).click(),
  ]);
  const target = path.join(outDir, name);
  await download.saveAs(target);
  return target;
}

(async () => {
  const browser = await chromium.launch({ headless: true, executablePath: chrome });
  const result = { base, steps, errors: [] };
  const admin = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const adminPage = await admin.newPage();
  adminPage.on('dialog', d => d.accept());
  adminPage.on('pageerror', e => result.errors.push('admin: ' + e.message));
  await login(adminPage, adminToken);
  await adminPage.screenshot({ path: path.join(outDir, 'browser-admin.png'), fullPage: true });
  step('admin-login', { who: (await adminPage.textContent('#who')).trim() });

  const users = {};
  for (const key of ['a', 'b']) {
    const username = `web-${key}-${suffix}`;
    const created = await api('POST', '/api/admin/users', { username, role: 'user' }, adminToken);
    users[key] = { username, token: created.token, id: created.id };
  }
  step('admin-creates-two-developers', { users: [users.a.username, users.b.username] });

  const ctxA = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const a = await ctxA.newPage();
  a.on('dialog', d => d.accept());
  a.on('pageerror', e => result.errors.push('dev-a: ' + e.message));
  await login(a, users.a.token);
  const agentA = `web-configured-${suffix}`;
  await createAgent(a, agentA, 'container');
  await saveAndDeploy(a, 'web-service');
  step('dev-a-publish-deploy');
  await a.click('button:has-text("调试")');
  await a.waitForSelector('#session-view:not(.hidden)');
  await sendTurn(a, '请用一句话说明你能处理什么文件。');
  step('dev-a-debug-turn');

  await newSession(a, agentA, 'web-service');
  await uploadCsv(a);
  for (const text of ['请分析 data.csv 的行数和 amount 合计。', 'amount 的最大值是多少？', '请把结论写入 report.md。']) {
    await sendTurn(a, text);
  }
  const lastCard = a.locator('#turns .card').last();
  await lastCard.getByRole('button', { name: '执行证据' }).click();
  await a.waitForSelector('#turn-evidence:not(.hidden)');
  await a.screenshot({ path: path.join(outDir, 'browser-dev-a-evidence.png'), fullPage: true });
  await a.locator('#files tr', { hasText: 'report.md' }).getByRole('button', { name: '历史' }).click();
  await a.waitForFunction(() => document.querySelector('#file-preview').textContent.includes('历史版本'));
  await a.screenshot({ path: path.join(outDir, 'browser-dev-a-history.png'), fullPage: true });
  const reportPath = await downloadReport(a, 'browser-dev-a-report.md');
  step('dev-a-three-turns-report-version', { report: reportPath });

  const ctxB = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const b = await ctxB.newPage();
  b.on('dialog', d => d.accept());
  b.on('pageerror', e => result.errors.push('dev-b: ' + e.message));
  await login(b, users.b.token);
  await tab(b, 'Agents');
  const agentsTextB = await b.textContent('#agents');
  if (agentsTextB.includes(agentA)) throw new Error('developer B can see developer A agent');
  await b.screenshot({ path: path.join(outDir, 'browser-dev-b-isolation.png'), fullPage: true });
  step('dev-b-owner-isolation');

  const agentB = `web-byo-${suffix}`;
  await createAgent(b, agentB, 'container');
  await b.click('button:has-text("载入 BYO 示例")');
  await b.waitForFunction(() => document.querySelector('#source').value.length > 100);
  await b.selectOption('#mode', 'byo');
  await b.click('button:has-text("保存草稿")');
  await b.click('button:has-text("发布为不可变版本")');
  await b.waitForFunction(() => document.querySelectorAll('#versions tr').length > 0);
  await b.locator('#versions tr').filter({ hasNotText: '调试' }).last()
    .getByRole('button', { name: '发布' }).click();
  await b.waitForFunction(() => document.querySelectorAll('#publications tr').length > 0);
  await b.locator('#publications tr').last().getByRole('button', { name: '用于部署' }).click();
  await b.fill('#dname', 'byo-service');
  await b.click('button:has-text("部署所选发布")');
  await b.waitForFunction(() => document.querySelector('#endpoint-token').textContent.includes('Endpoint token'));
  await newSession(b, agentB, 'byo-service');
  await uploadCsv(b);
  await sendTurn(b, '请按 BYO 逻辑分析 CSV 并写出 report.md。');
  const byoReport = await downloadReport(b, 'browser-dev-b-report.md');
  step('dev-b-byo-path', { report: byoReport });

  const mobile = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true });
  const m = await mobile.newPage();
  m.on('pageerror', e => result.errors.push('mobile: ' + e.message));
  await login(m, users.a.token);
  await tab(m, 'Agents');
  const overflow = await m.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 2);
  await m.screenshot({ path: path.join(outDir, 'browser-mobile-dev-a.png'), fullPage: true });
  if (overflow) throw new Error('mobile horizontal overflow');
  step('mobile-main-flow-skeleton', { overflow: false });

  await browser.close();
  fs.writeFileSync(path.join(outDir, 'browser-acceptance.json'), JSON.stringify(result, null, 2));
  console.log('browser acceptance ok');
})().catch(async (e) => {
  console.error(e.stack || e);
  fs.writeFileSync(path.join(outDir, 'browser-acceptance.json'), JSON.stringify({ base, steps, error: String(e) }, null, 2));
  process.exit(1);
});
