#!/usr/bin/env node
/* Batch B real-browser acceptance.
 *
 * Console: create a BYO memory agent, bind a Skill + long-term Memory, publish
 * v1, deploy, create a session, then publish v2 and prove the old session stays
 * on v1.  Create two customer applications in the console, bind the same
 * deployment, and issue separate server-side credentials.
 * Reference client: two backends/ports, Alice/Bob, file and long-term Memory
 * isolation, cross-application isolation for the same end_user.
 */
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright-core');
const { spawn } = require('child_process');
const fs = require('fs');
const path = require('path');

const base = (process.env.AGENTONE_BASE_URL || 'http://172.16.3.14:30088').replace(/\/$/, '');
const adminToken = process.env.AGENTONE_ADMIN_TOKEN || '';
const outDir = process.env.AGENTONE_EVIDENCE_DIR || 'evidence/batch-b/2026-11-21';
const suffix = Date.now().toString(36);
const servers = [];
let promptValue = '';
const steps = [];
const errors = [];

if (!adminToken) { console.error('AGENTONE_ADMIN_TOKEN required'); process.exit(2); }
fs.mkdirSync(outDir, { recursive: true });

function step(name, detail) {
  steps.push({ name, detail: detail || {}, at: new Date().toISOString() });
  console.log('PASS', name);
}
function fail(name, error) {
  errors.push(`${name}: ${error}`);
  console.error('FAIL', name, error);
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
async function waitPort(port) {
  for (let i = 0; i < 80; i++) {
    try {
      const r = await fetch(`http://127.0.0.1:${port}/`);
      if (r.ok) return;
    } catch (e) {}
    await new Promise(r => setTimeout(r, 250));
  }
  throw new Error('reference backend did not start on ' + port);
}
function startServer(port, env) {
  const child = spawn('python3', ['examples/batch_b_customer_app/server.py'], {
    cwd: process.cwd(),
    env: { ...process.env, ...env, PORT: String(port), NO_PROXY: '127.0.0.1,localhost', no_proxy: '127.0.0.1,localhost' },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  let log = '';
  child.stdout.on('data', d => { log += d.toString(); });
  child.stderr.on('data', d => { log += d.toString(); });
  servers.push({ child, log: () => log });
  return child;
}
async function login(page, token) {
  await page.goto(base, { waitUntil: 'networkidle' });
  await page.fill('#token', token);
  await page.click('button:has-text("登录")');
  await page.waitForSelector('#app:not(.hidden)', { timeout: 20000 });
}
async function tab(page, name) {
  await page.click(`.tabs button:has-text("${name}")`);
}
async function createAgent(page, name) {
  await tab(page, 'Agents');
  await page.fill('#aname', name);
  await page.selectOption('#akind', 'container');
  await page.click('button:has-text("创建 Agent")');
  const row = page.locator('#agents tr', { hasText: name });
  await row.getByRole('button', { name: '编辑' }).click();
  await page.waitForSelector('#editor:not(.hidden)');
  await page.waitForTimeout(800);  // openAgent loads the draft asynchronously
}
async function createApp(page, name, deploymentId) {
  await tab(page, '应用');
  await page.fill('#app-name', name);
  await page.click('button:has-text("创建应用")');
  const row = page.locator('#apps tr', { hasText: name });
  await row.waitFor();
  promptValue = String(deploymentId);
  await row.getByRole('button', { name: '绑定服务' }).click();
  await new Promise(r => setTimeout(r, 500));
  await page.evaluate(() => { const el = document.querySelector('#app-out'); if (el) { el.textContent = ''; el.classList.add('hidden'); } });
  await row.getByRole('button', { name: '签发凭据' }).click();
  await page.waitForFunction(() => {
    const el = document.querySelector('#app-out');
    return el && !el.classList.contains('hidden') && el.textContent.includes('应用凭据');
  }, null, { timeout: 20000 });
  const text = await page.textContent('#app-out');
  const match = text.match(/只放客户后端）：\s*(\S+)/);
  if (!match) throw new Error('credential token not found in console');
  return match[1];
}
async function newAgentSession(page) {
  await page.locator('#deployments tr').first().getByRole('button', { name: '新会话' }).click();
  await page.waitForSelector('#session-view:not(.hidden)', { timeout: 20000 });
}
async function sendConsoleTurn(page, text) {
  const before = await page.locator('#turns .card').count();
  await page.fill('#turn-input', text);
  await page.click('button:has-text("发送")');
  await page.waitForFunction((n) => {
    const cards = [...document.querySelectorAll('#turns .card')];
    return cards.length > n && /SUCCEEDED|FAILED|CANCELLED/.test(cards[cards.length - 1].textContent);
  }, before, { timeout: 900000 });
  const last = page.locator('#turns .card').last();
  const content = await last.textContent();
  if (!content.includes('SUCCEEDED')) throw new Error('console turn failed: ' + content.slice(0, 200));
}
async function refLogin(page, user) {
  await page.click(`button:has-text("切换 ${user}")`);
  try {
    await page.waitForFunction(u => document.querySelector('#user')?.textContent === u.toLowerCase(), user, { timeout: 20000 });
  } catch (e) {
    const body = await page.textContent('body');
    const logs = servers.map(s => s.log()).join('\n---\n');
    console.error('REF LOGIN DEBUG user=', user, 'body=', body.slice(0, 1200), 'logs=', logs.slice(0, 2000));
    throw e;
  }
}
async function refNewSession(page) {
  await page.click('button:has-text("新建 AgentOne 会话")');
  await page.waitForFunction(() => document.querySelector('#sid')?.textContent.includes('会话'));
}
async function refUpload(page, name, content) {
  await page.fill('#fname', name);
  await page.setInputFiles('#file', { name, mimeType: 'text/csv', buffer: Buffer.from(content) });
  await page.click('button:has-text("上传")');
  await page.waitForFunction(n => document.querySelector('#files')?.textContent.includes(n), name);
}
async function refTurn(page, text) {
  await page.evaluate(() => { const el = document.querySelector('#msg'); if (el) el.textContent = ''; });
  await page.fill('#text', text);
  await page.click('button:has-text("发送")');
  await page.waitForFunction(() => /结束：(SUCCEEDED|FAILED|CANCELLED)/.test(document.querySelector('#msg')?.textContent || ''), null, { timeout: 900000 });
  const msg = await page.textContent('#msg');
  if (!msg.includes('SUCCEEDED')) throw new Error('reference turn failed: ' + msg);
}
async function refState(page) {
  const state = await page.evaluate(async () => {
    const r = await fetch('/api/state');
    return r.json();
  });
  return state.turns || [];
}
async function checkNoOverflow(page, label) {
  const ok = await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1);
  if (!ok) throw new Error(label + ' has horizontal overflow');
}

const MEMORY_SOURCE = `def execute(context, call):
    before = call('memory.get', scope='long_term', key='secret')
    item = before.get('item') if isinstance(before, dict) else None
    revision = item.get('revision') if item else None
    if revision:
        put = call('memory.put', scope='long_term', key='secret',
                   value=context['input'], expected_revision=revision)
    else:
        put = call('memory.put', scope='long_term', key='secret',
                   value=context['input'])
    after = call('memory.get', scope='long_term', key='secret')
    return {'assistant_message': 'memory: ' + str((after.get('item') or {}).get('value')),
            'result': {'end_user': context.get('end_user_id'),
                       'application_id': context.get('application_id'),
                       'before': (before.get('item') if isinstance(before, dict) else before),
                       'put': put, 'after': (after.get('item') if isinstance(after, dict) else after)},
            'workspace_commit': {'files': []}, 'checkpoint': {}}
`;

(async () => {
  let browser;
  try {
    const dev = await api('POST', '/api/admin/users', {
      username: 'b2b-web-' + suffix, role: 'user' }, adminToken);
    const owner = dev.token;
    step('admin-creates-developer', { username: dev.username, id: dev.id });
    const skill = await api('POST', '/api/skills', {
      name: 'memory-web-' + suffix,
      content: 'Use exact values. Never invent memory contents.' }, owner);
    const skillVersion = await api('POST', `/api/skills/${skill.id}/publish`, {}, owner);

    browser = await chromium.launch({ headless: true });
    const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
    const page = await context.newPage();
    page.on('dialog', async d => { await d.accept(d.type() === 'prompt' ? promptValue : undefined); });
    page.on('pageerror', e => errors.push('console: ' + e.message));
    await login(page, owner);
    await page.screenshot({ path: path.join(outDir, 'batch-b-console-desktop.png'), fullPage: true });

    const agentName = 'memory-agent-' + suffix;
    await createAgent(page, agentName);
    await page.selectOption('#mode', 'byo');
    await page.fill('#source', MEMORY_SOURCE);
    await page.check('#cap-mem-long');
    await page.fill('#cap-skills', skillVersion.id);
    await page.click('button:has-text("保存草稿")');
    await page.waitForFunction(() => document.querySelector('#draft-msg')?.textContent.includes('已保存'));
    await page.click('button:has-text("发布为不可变版本")');
    await page.waitForFunction(() => document.querySelectorAll('#versions tr').length > 0);
    const versions = await api('GET', `/api/agents/${await agentId(page)}/versions`, undefined, owner);
    const v1 = versions.items.find(v => v.mode === 'byo');
    if (!v1) throw new Error('v1 not found');
    await page.locator('#versions tr', { hasText: v1.id }).getByRole('button', { name: '发布' }).click();
    await page.waitForFunction(() => document.querySelectorAll('#publications tr').length > 0);
    await page.locator('#publications tr').last().getByRole('button', { name: '用于部署' }).click();
    await page.fill('#dname', 'memory-service');
    await page.click('button:has-text("部署所选发布")');
    await page.waitForFunction(() => document.querySelector('#endpoint-token')?.textContent.includes('Endpoint token'));
    const deployments = await api('GET', `/api/agents/${await agentId(page)}/deployments`, undefined, owner);
    const deployment = deployments.items.find(d => d.name === 'memory-service' && d.state === 'ACTIVE');
    if (!deployment) throw new Error('deployment not found');
    step('console-agent-capabilities-v1', { version: v1.id, deployment: deployment.id,
      skill: skillVersion.id });

    await newAgentSession(page);
    const sessions = await api('GET', '/api/sessions', undefined, owner);
    const consoleSession = sessions.items.find(s => s.deployment_id === deployment.id);
    if (!consoleSession) throw new Error('console session not found');

    // Publish v2 but keep the deployment on v1.
    await tab(page, 'Agents');
    await page.locator('#agents tr', { hasText: agentName }).getByRole('button', { name: '编辑' }).click();
    await page.waitForTimeout(800);
    await page.fill('#source', MEMORY_SOURCE + '\n# version two\n');
    await page.click('button:has-text("保存草稿")');
    await page.click('button:has-text("发布为不可变版本")');
    await page.waitForFunction((n) => document.querySelectorAll('#versions tr').length > n, 1);
    const versions2 = await api('GET', `/api/agents/${await agentId(page)}/versions`, undefined, owner);
    const v2 = versions2.items.find(v => v.seq === 2);
    if (!v2) throw new Error('v2 not found');
    await page.locator('#versions tr', { hasText: v2.id }).getByRole('button', { name: '发布' }).click();
    await page.waitForFunction((n) => document.querySelectorAll('#publications tr').length > n, 1);
    const afterPublish = await api('GET', `/api/deployments/${deployment.id}`, undefined, owner);
    if (afterPublish.active_version_id !== v1.id) throw new Error('deployment moved off v1');
    step('console-v2-published-deployment-stays-v1', { v1: v1.id, v2: v2.id });

    // Old console session must still execute v1.
    await api('POST', `/api/sessions/${consoleSession.id}/turns`, { input: 'old-version' }, owner);
    let oldTurn = null;
    for (let i = 0; i < 300; i++) {
      const list = await api('GET', `/api/sessions/${consoleSession.id}/turns`, undefined, owner);
      oldTurn = (list.items || []).find(t => t.input === 'old-version');
      if (oldTurn && ['SUCCEEDED', 'FAILED', 'CANCELLED'].includes(oldTurn.state)) break;
      await new Promise(r => setTimeout(r, 1000));
    }
    if (!oldTurn || oldTurn.state !== 'SUCCEEDED') throw new Error('old session turn failed');
    const oldDetail = await api('GET', '/api/turns/' + oldTurn.id, undefined, owner);
    if (oldDetail.execution.version_id !== v1.id) throw new Error('old session not pinned to v1');
    step('old-session-version-fixed', { version: oldDetail.execution.version_id });

    const appA = 'customer-a-' + suffix;
    const appB = 'customer-b-' + suffix;
    const tokenA = await createApp(page, appA, deployment.id);
    const tokenB = await createApp(page, appB, deployment.id);
    step('console-two-apps-bound', { appA, appB, deployment: deployment.id });

    const envA = { AGENTONE_BASE_URL: base, AGENTONE_APP_ID: '', AGENTONE_APP_TOKEN: tokenA,
      AGENTONE_DEPLOYMENT_ID: deployment.id };
    const apps = await api('GET', '/api/applications', undefined, owner);
    const appAId = apps.items.find(a => a.name === appA).id;
    const appBId = apps.items.find(a => a.name === appB).id;
    envA.AGENTONE_APP_ID = appAId;
    startServer(8081, envA);
    startServer(8082, { ...envA, AGENTONE_APP_ID: appBId, AGENTONE_APP_TOKEN: tokenB });
    await waitPort(8081); await waitPort(8082);
    step('reference-backends-started', { ports: [8081, 8082] });

    const refA = await context.newPage();
    refA.on('dialog', async d => { await d.accept(); });
    refA.on('pageerror', e => errors.push('refA: ' + e.message));
    await refA.goto('http://127.0.0.1:8081');
    await refLogin(refA, 'Alice');
    await refNewSession(refA);
    await refUpload(refA, 'alice.csv', 'name,amount\nA,10\n');
    await refTurn(refA, 'alpha-secret');
    let state = await refState(refA);
    let last = state[state.length - 1];
    if (last.result.before !== null || last.result.after.value !== 'alpha-secret'
        || last.result.end_user !== 'alice') throw new Error('Alice memory write failed');
    step('app-a-alice-file-memory', { user: last.result.end_user });

    await refLogin(refA, 'Bob');
    await refNewSession(refA);
    const bobFiles = await refA.textContent('#files');
    if (bobFiles.trim() !== '[]') throw new Error('Bob saw Alice file: ' + bobFiles.slice(0, 200));
    await refTurn(refA, 'bob-secret');
    state = await refState(refA);
    last = state[state.length - 1];
    if (last.result.before !== null || last.result.after.value !== 'bob-secret') {
      throw new Error('Bob memory isolation failed');
    }
    step('app-a-bob-isolated-file-memory', { files: bobFiles.trim().slice(0, 80) });

    await refLogin(refA, 'Alice');
    await refA.click('button:has-text("刷新")');
    await refA.waitForFunction(() => document.querySelector('#files')?.textContent.includes('alice.csv'));
    await refTurn(refA, 'alpha-check');
    state = await refState(refA);
    last = state[state.length - 1];
    if (last.result.before.value !== 'alpha-secret' || last.result.after.value !== 'alpha-check') {
      throw new Error('Alice memory persistence failed');
    }
    step('app-a-alice-memory-persists', {});

    const refB = await context.newPage();
    refB.on('dialog', async d => { await d.accept(); });
    refB.on('pageerror', e => errors.push('refB: ' + e.message));
    await refB.goto('http://127.0.0.1:8082');
    await refLogin(refB, 'Alice');
    await refNewSession(refB);
    const crossFiles = await refB.textContent('#files');
    if (crossFiles.trim() !== '[]') throw new Error('app B Alice saw app A file: ' + crossFiles.slice(0, 200));
    await refTurn(refB, 'beta-secret');
    state = await refState(refB);
    last = state[state.length - 1];
    if (last.result.before !== null || last.result.after.value !== 'beta-secret') {
      throw new Error('cross-app memory isolation failed');
    }
    step('app-b-alice-isolated-cross-app', { files: crossFiles.trim().slice(0, 80) });

    await refA.click('button:has-text("刷新")');
    await refTurn(refA, 'alpha-final');
    state = await refState(refA);
    last = state[state.length - 1];
    if (last.result.before.value !== 'alpha-check' || last.result.after.value !== 'alpha-final') {
      throw new Error('app B memory leaked into app A');
    }
    step('app-a-alice-not-affected-by-app-b', {});

    // Reference turns must carry the deployment's v1 execution.
    const refSessions = await api('GET', '/api/sessions', undefined, owner);
    const refTurnIds = [];
    for (const session of refSessions.items.filter(s => s.deployment_id === deployment.id)) {
      const turns = await api('GET', `/api/sessions/${session.id}/turns`, undefined, owner);
      for (const t of turns.items || []) if (['alpha-secret', 'bob-secret', 'beta-secret'].includes(t.input)) refTurnIds.push(t.id);
    }
    for (const id of refTurnIds) {
      const detail = await api('GET', '/api/turns/' + id, undefined, owner);
      if (detail.execution.version_id !== v1.id) throw new Error('reference turn not on v1');
    }
    step('reference-turns-version-fixed', { turns: refTurnIds.length });

    await page.screenshot({ path: path.join(outDir, 'batch-b-console-reference-desktop.png'), fullPage: true });
    await refA.screenshot({ path: path.join(outDir, 'batch-b-reference-alice-desktop.png'), fullPage: true });
    await page.setViewportSize({ width: 390, height: 844 });
    await page.screenshot({ path: path.join(outDir, 'batch-b-console-mobile.png'), fullPage: true });
    await checkNoOverflow(page, 'console mobile');
    await refA.setViewportSize({ width: 390, height: 844 });
    await page.waitForTimeout(300);
    await refA.screenshot({ path: path.join(outDir, 'batch-b-reference-mobile.png'), fullPage: true });
    await checkNoOverflow(refA, 'reference mobile');
    step('mobile-layout-no-horizontal-overflow', {});

    const result = { ok: errors.length === 0, base, suffix, steps, errors,
      appA: appAId, appB: appBId, deployment: deployment.id, version: v1.id };
    fs.writeFileSync(path.join(outDir, 'batch-b-browser-acceptance.json'),
      JSON.stringify(result, null, 2));
    console.log(JSON.stringify(result, null, 2));
    if (errors.length) process.exitCode = 1;
  } catch (error) {
    fail('browser-acceptance', error.stack || error.message);
    const result = { ok: false, base, suffix, steps, errors };
    fs.writeFileSync(path.join(outDir, 'batch-b-browser-acceptance.json'),
      JSON.stringify(result, null, 2));
    console.log(JSON.stringify(result, null, 2));
    process.exitCode = 1;
  } finally {
    for (const s of servers) { try { s.child.kill('SIGTERM'); } catch (e) {} }
    if (browser) await browser.close();
  }
})();

async function agentId(page) {
  const id = await page.evaluate(() => {
    const row = document.querySelector('#agents tr');
    return row ? row.querySelector('code')?.textContent : null;
  });
  if (!id) throw new Error('agent id not found');
  return id;
}
