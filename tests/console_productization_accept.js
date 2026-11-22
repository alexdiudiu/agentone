#!/usr/bin/env node
/* Console productization acceptance: real browser, real API, one flow. */
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright-core');
const fs = require('fs');
const path = require('path');

const base = (process.env.AGENTONE_BASE_URL || 'http://172.16.3.14:30088').replace(/\/$/, '');
const admin = process.env.AGENTONE_ADMIN_TOKEN || '';
const out = process.env.AGENTONE_EVIDENCE_DIR || 'evidence/console-productization/2026-11-21';
if (!admin) { console.error('AGENTONE_ADMIN_TOKEN required'); process.exit(2); }
fs.mkdirSync(out, { recursive: true });

const steps = [];
const errors = [];
function step(name, detail) { steps.push({ name, ok: true, detail: detail || {} }); console.log('PASS', name); }
async function api(method, p, body, token) {
  const r = await fetch(base + p, { method, headers: { 'Content-Type': 'application/json', ...(token ? { Authorization: 'Bearer ' + token } : {}) }, body: body === undefined ? undefined : JSON.stringify(body) });
  const text = await r.text();
  let data; try { data = text ? JSON.parse(text) : {}; } catch (e) { data = { raw: text }; }
  if (!r.ok) throw new Error(`${method} ${p} -> ${r.status} ${JSON.stringify(data)}`);
  return data;
}
(async () => {
  let browser;
  try {
    const suffix = Date.now().toString(36);
    const dev = await api('POST', '/api/admin/users', { username: 'console-accept-' + suffix, role: 'user' }, admin);
    const token = dev.token;

    browser = await chromium.launch({ headless: true });
    const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    const page = await context.newPage();
    page.on('pageerror', e => errors.push(e.message));
    page.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
    page.on('dialog', async d => { if (d.type() === 'prompt') await d.accept(d.message().includes('服务名称') ? '产品化验收服务' : '验收切换'); else await d.accept(); });

    const root = await fetch(base + '/');
    const next = await fetch(base + '/next/');
    const classic = await fetch(base + '/classic');
    if (!root.ok || !next.ok || !classic.ok) throw new Error('console entry unavailable');
    step('entries', { root: root.status, next: next.status, classic: classic.status });

    await page.goto(base + '/', { waitUntil: 'networkidle' });
    await page.fill('#login-token', token);
    await page.click('#login-form button');
    await page.waitForSelector('#app:not(.hidden)', { timeout: 20000 });
    step('login', { user: dev.username });
    await page.screenshot({ path: path.join(out, 'overview-desktop.png'), fullPage: true });

    await page.click('[data-route="agents"]');
    await page.click('#new-agent');
    await page.fill('#new-name', '产品化验收智能体');
    await page.click('#create-agent');
    await page.waitForSelector('#system', { timeout: 20000 });
    await page.fill('#system', '你是销售分析助手。用一句话回答，并说明可以处理 CSV 文件。');
    await page.check('#mem-long');
    await page.click('#save');
    const versionCount = await page.locator('[data-publish]').count();
    await page.click('#create-version');
    await page.waitForFunction(n => document.querySelectorAll('[data-publish]').length > n, versionCount, { timeout: 20000 });
    await page.locator('[data-publish]').last().click();
    await page.waitForSelector('[data-deploy]', { timeout: 20000 });
    await page.locator('[data-deploy]').last().click();
    await page.waitForFunction(() => document.querySelector('#view')?.innerText.includes('修订与回滚'), null, { timeout: 30000 });
    const serviceText = await page.textContent('#view');
    if (!serviceText.includes('r1')) throw new Error('service revision r1 missing');
    step('agent-version-service', { revision: 'r1' });
    await page.screenshot({ path: path.join(out, 'service-desktop.png'), fullPage: true });

    await page.click('#new-session');
    await page.waitForFunction(() => document.querySelector('#view')?.innerText.includes('轮次'), null, { timeout: 20000 });
    await page.fill('#turn-input', '请用一句话说明你可以处理什么文件。');
    await page.click('#send-turn');
    await page.waitForFunction(() => /SUCCEEDED|FAILED|CANCELLED/.test(document.querySelector('#view')?.innerText || ''), null, { timeout: 900000 });
    const sessionText = await page.textContent('#view');
    if (!sessionText.includes('SUCCEEDED')) throw new Error('session turn failed');
    step('session-turn', { state: 'SUCCEEDED' });
    await page.screenshot({ path: path.join(out, 'session-desktop.png'), fullPage: true });

    await page.click('[data-route="agents"]');
    await page.locator('[data-edit]').last().click();
    await page.waitForSelector('#system', { timeout: 20000 });
    await page.fill('#system', '你是销售分析助手 v2。用一句话回答。');
    await page.click('#save');
    const versionCount2 = await page.locator('[data-publish]').count();
    await page.click('#create-version');
    await page.waitForFunction(n => document.querySelectorAll('[data-publish]').length > n, versionCount2, { timeout: 20000 });
    const pubCount = await page.locator('[data-deploy]').count();
    await page.locator('[data-publish]').last().click();
    await page.waitForFunction(n => document.querySelectorAll('[data-deploy]').length > n, pubCount, { timeout: 20000 });
    await page.click('[data-route="services"]');
    await page.locator('[data-service]').last().click();
    await page.waitForFunction(() => document.querySelector('#view')?.innerText.includes('修订与回滚'), null, { timeout: 20000 });
    try { await page.click('#switch'); } catch (e) { console.log('SWITCH DEBUG', (await page.textContent('#view')).slice(0,1200)); await page.screenshot({path:path.join(out,'switch-fail.png'),fullPage:true}); throw e; }
    await page.waitForSelector('#switch-pub');
    const values = await page.locator('#switch-pub option').evaluateAll(opts => opts.map(o => o.value));
    await page.selectOption('#switch-pub', values[values.length - 1]);
    await page.click('#do-switch');
    await page.waitForFunction(() => document.querySelector('#view')?.innerText.includes('r2'), null, { timeout: 20000 });
    step('service-revision-switch', { generation: 2 });
    await page.screenshot({ path: path.join(out, 'service-r2-desktop.png'), fullPage: true });

    await page.click('[data-route="apps"]');
    await page.fill('#app-name', '产品化验收客户应用');
    await page.click('#create-app');
    await page.waitForFunction(() => document.querySelector('#view')?.innerText.includes('服务绑定'), null, { timeout: 20000 });
    const bind = page.locator('#bind-service option').first();
    if (await bind.count()) { await page.selectOption('#bind-service', await bind.getAttribute('value')); await page.click('#bind'); await page.waitForTimeout(800); }
    await page.click('#issue');
    await page.waitForSelector('.modal-card .codebox', { timeout: 20000 });
    const credentialText = await page.textContent('.modal-card .codebox');
    if (credentialText.length < 20) throw new Error('credential modal missing');
    await page.click('[data-modal-close]');
    await page.waitForTimeout(500);
    step('application-credential', { one_time_modal: true });
    await page.screenshot({ path: path.join(out, 'application-desktop.png'), fullPage: true });

    await page.setViewportSize({ width: 390, height: 844 });
    await page.waitForTimeout(400);
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
    if (overflow) throw new Error('mobile horizontal overflow');
    await page.screenshot({ path: path.join(out, 'application-mobile.png'), fullPage: true });
    step('mobile', { overflow: false });

    const result = { ok: errors.length === 0, base, steps, errors };
    fs.writeFileSync(path.join(out, 'acceptance.json'), JSON.stringify(result, null, 2));
    console.log(JSON.stringify(result, null, 2));
    if (errors.length) process.exitCode = 1;
  } catch (error) {
    errors.push(String(error.stack || error));
    const result = { ok: false, base, steps, errors };
    fs.writeFileSync(path.join(out, 'acceptance.json'), JSON.stringify(result, null, 2));
    console.log(JSON.stringify(result, null, 2));
    process.exitCode = 1;
  } finally {
    if (browser) await browser.close();
  }
})();
