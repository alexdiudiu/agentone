#!/usr/bin/env node
/* Local real-browser v8 console shell + Runtime chain checks with intercepted API fixtures. */
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || '/tmp/agentone-pw/node_modules/playwright-core');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const root = path.resolve(__dirname, '..');
const out = path.join(root, 'output/playwright/console-v8-20261224');
(async () => {
  const browser = await chromium.launch({ headless: true, executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    const agent = { id: 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa', name: '订单运营智能体', runtime_kind: 'container', state: 'ACTIVE' };
    const service = { id: 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb', agent_id: agent.id, name: '订单运营 Runtime', state: 'ACTIVE', generation: 1, active_version_id: 'cccccccc-cccc-cccc-cccc-cccccccccccc', service_mode: 'service', created_at: '2026-12-24T10:00:00Z', updated_at: '2026-12-24T10:05:00Z' };
    const rev = { id: 'dddddddd-dddd-dddd-dddd-dddddddddddd', generation: 1, version_seq: 1, publication_id: 'eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee', action: 'CREATE', created_at: '2026-12-24T10:05:00Z', source_type: 'harness', model_connection_id: 'ffffffff-ffff-ffff-ffff-ffffffffffff', memory_instance_id: null, memory_policy: {}, capability_bindings: {}, runtime_config: { runtime_kind: 'cube', protocols: ['http', 'mcp', 'a2a'], network_mode: 'public', network_config: {}, lifecycle: { idle_seconds: 180, max_seconds: 900 }, resources: { cpu: '1', memory: '2Gi' } } };
    const session = { id: '11111111-1111-1111-1111-111111111111', deployment_id: service.id, agent_id: agent.id, version_id: 'cccccccc-cccc-cccc-cccc-cccccccccccc', title: 'Runtime 测试', state: 'ACTIVE', created_at: '2026-12-24T10:10:00Z' };
    let policyLayers = { loop: { active: null, versions: [], sets: [], bindings: [] }, tool: { active: null, versions: [], sets: [], bindings: [] }, app: { active: null, versions: [], sets: [], bindings: [] } };
    let lastPolicyBody = null, lastSetBody = null, lastSetMetaBody = null, lastBindBody = null, lastExplainBody = null, lastUserBody = null, lastTenantLimitsBody = null;
    const longTurnInput = '这是一段很长的会话输入。'.repeat(30);
    const longTurnOutput = Array.from({length: 20}, (_, i) => `第 ${i + 1} 行回复内容`).join('\n');
    const sessionTurns = [
      { id: 'turn-short', seq: 1, state: 'SUCCEEDED', input: '短问题', assistant_message: '短回复' },
      { id: 'turn-long', seq: 2, state: 'SUCCEEDED', input: longTurnInput, assistant_message: longTurnOutput }
    ];
    let membersList = [{ user_id: 'u1', username: 'tenant-admin', role: 'admin', created_at: '2026-12-24T10:00:00Z' }];
    await page.route('**/*', async route => {
      const req = route.request(); const p = new URL(req.url()).pathname; const m = req.method();
      if (p === '/') return route.fulfill({ contentType: 'text/html', body: fs.readFileSync(path.join(root, 'agentone/web/console/index.html'), 'utf8') });
      if (p.startsWith('/next/')) return route.fulfill({ contentType: p.endsWith('.js') ? 'text/javascript' : 'text/css', body: fs.readFileSync(path.join(root, 'agentone/web/console', path.basename(p)), 'utf8') });
      const json = body => route.fulfill({ json: body });
      if (m !== 'GET') {
        if (p === '/api/policy/versions') {
          const body = JSON.parse(req.postData() || '{}');
          lastPolicyBody = body;
          const now = '2026-12-24T11:00:00Z';
          policyLayers[body.layer].active = { id: 'policy-1', revision: 1, rules: { rules: body.rules }, note: body.note, created_at: now };
          policyLayers[body.layer].versions = [{ revision: 1, state: 'ACTIVE', note: body.note, created_at: now }];
          return json({ id: 'policy-1', revision: 1, state: 'ACTIVE' });
        }
        if (p === '/api/policy/sets') {
          const body = JSON.parse(req.postData() || '{}');
          lastSetBody = body;
          const now = '2026-12-24T11:10:00Z';
          const set = { id: 'pset-local-1', layer: body.layer, name: body.name, description: body.description, state: 'ACTIVE', binding_count: 0, created_at: now,
            active: { id: 'psv-local-1', revision: 1, state: 'ACTIVE', note: body.note, rules: { rules: body.rules }, created_at: now },
            versions: [{ id: 'psv-local-1', revision: 1, state: 'ACTIVE', note: body.note, rules: { rules: body.rules }, created_at: now }] };
          policyLayers[body.layer].sets.push(set);
          return json(set);
        }
        if (p === '/api/policy/bindings') {
          const body = JSON.parse(req.postData() || '{}');
          lastBindBody = body;
          const now = '2026-12-24T11:15:00Z';
          const set = policyLayers[body.layer].sets.find(x => x.id === body.policy_set_id);
          set.binding_count = (set.binding_count || 0) + 1;
          const id = 'pbind-local-' + (policyLayers[body.layer].bindings.length + 1);
          policyLayers[body.layer].bindings.push({ id, layer: body.layer, policy_set_id: body.policy_set_id,
            policy_set_name: set.name, target_kind: body.target_kind, target_id: body.target_id,
            target_detail: body.target_detail || null, editable: true, enabled: true,
            pinned_revision: body.pinned_revision, active_revision: 1, effective_revision: body.pinned_revision || 1, created_at: now });
          return json({ id, layer: body.layer });
        }
        if (/^\/api\/policy\/sets\/[^/]+\/update$/.test(p)) {
          const id = p.split('/')[4];
          const body = JSON.parse(req.postData() || '{}');
          lastSetMetaBody = body;
          for (const layer of Object.keys(policyLayers)) {
            const set = policyLayers[layer].sets.find(x => x.id === id);
            if (set) { set.name = body.name; set.description = body.description; }
          }
          return json({ id, name: body.name });
        }
        if (p === '/api/policy/explain') {
          const body = JSON.parse(req.postData() || '{}');
          lastExplainBody = body;
          const binding = policyLayers[body.layer].bindings[0];
          const set = binding ? policyLayers[body.layer].sets.find(x => x.id === binding.policy_set_id) : null;
          return json({ decision: 'REQUIRE_APPROVAL', reason: '专属策略审批', source: 'policy',
            policy_scope: 'binding:runtime', policy_version: null, platform_policy_version: null,
            policy_set_id: set?.id, policy_set_name: set?.name, policy_set_version: 1,
            binding_target_kind: 'runtime', binding_target_id: binding?.target_id,
            trace: [
              { source: 'platform', revision: null, rule_count: 0, match: null },
              { source: 'tenant', revision: null, rule_count: 0, match: null },
              { source: 'binding', binding_id: binding?.id, target_kind: 'runtime', target_id: binding?.target_id,
                policy_set_id: set?.id, policy_set_name: set?.name, revision: 1, rule_count: 1,
                match: { decision: 'REQUIRE_APPROVAL', effect: 'require_approval', reason: '专属策略审批' } }
            ] });
        }
        if (p.startsWith('/api/policy/bindings/') && m === 'DELETE') {
          const id = p.split('/').pop();
          for (const layer of Object.keys(policyLayers)) policyLayers[layer].bindings = policyLayers[layer].bindings.filter(b => b.id !== id);
          return json({ id, deleted: true });
        }
        if (p.startsWith('/api/policy/sets/') && m === 'DELETE') {
          const id = p.split('/').pop();
          for (const layer of Object.keys(policyLayers)) { policyLayers[layer].sets = policyLayers[layer].sets.filter(s => s.id !== id); }
          return json({ id, deleted: true });
        }
        if (p === '/api/tenants/t1/users') {
          const body = JSON.parse(req.postData() || '{}');
          lastUserBody = body;
          membersList.push({ user_id: 'u2', username: body.username, role: body.role || 'user', created_at: '2026-12-24T12:00:00Z' });
          return json({ id: 'u2', username: body.username, role: body.role || 'user', tenant_id: 't1', password_login: true });
        }
        if (p === '/api/tenants/t1/limits') {
          const body = JSON.parse(req.postData() || '{}');
          lastTenantLimitsBody = body;
          return json({ tenant_id: 't1', items: [{ key: 'input_max_bytes', label: '单轮输入上限', group: '输入与模型', unit: 'bytes', description: '测试限制', limit: body.updates.input_max_bytes, platform_limit: 65536, default: 65536, min: 1024, max: 1048576, override: true }] });
        }
        if (p === '/api/sessions/' + session.id + '/turns') return json({ id: 'turn-x', job_id: 'job-x' });
        if (p === '/api/sessions/' + session.id) return json(session);
        if (p === '/api/deployments/' + service.id + '/sessions') return json({ id: session.id });
        if (p === '/api/deployments/' + service.id + '/runtime-binding') return json({ generation: 2 });
        return json({});
      }
      if (p === '/api/me') return json({ id: 'u1', username: 'tenant-admin', role: 'user', tenant_id: 't1', tenant: { id: 't1', name: '验收租户', state: 'ACTIVE' }, tenant_admin: true, tenants: [{ id: 't1', name: '验收租户', state: 'ACTIVE', role: 'admin' }] });
      if (p === '/api/policy') return json({ layers: policyLayers, decisions: [] });
      if (p === '/api/policy/catalog') return json({ tenant_id: 't1',
        members: membersList.map(m => ({ id: m.user_id, user_id: m.user_id, username: m.username, name: m.username, role: m.role })),
        agents: [{ id: agent.id, name: agent.name, owner_id: 'u1' }],
        deployments: [{ id: service.id, name: service.name, owner_id: 'u1', state: service.state, service_mode: service.service_mode, agent_id: agent.id }],
        applications: [],
        mcp_servers: [{ id: 'mcp-crm-1', name: 'CRM MCP', owner_id: 'u1', state: 'ACTIVE', scope: null, tools: ['get_ticket'] }] });
      if (p === '/api/tenants/t1/members') return json({ items: membersList });
      if (p === '/api/tenants/t1/quota') return json({ version_limit: null, session_limit: null, usage_limit: null });
      if (p === '/api/limits') return json({ items: [{ key: 'input_max_bytes', label: '单轮输入上限', group: '输入与模型', unit: 'bytes', description: '测试限制', limit: 65536, default: 65536, min: 1024, max: 1048576, override: false }] });
      if (p === '/api/tenants/t1/limits') return json({ tenant_id: 't1', items: [{ key: 'input_max_bytes', label: '单轮输入上限', group: '输入与模型', unit: 'bytes', description: '测试限制', limit: 65536, platform_limit: 65536, default: 65536, min: 1024, max: 1048576, override: false }] });
      if (p === '/api/model-status') return json({ configured: true, model: 'qwen2.5-7b' });
      if (p === '/api/agents') return json({ items: [agent] });
      if (p === '/api/deployments') return json({ items: [service] });
      if (p === '/api/deployments/' + service.id) return json(service);
      if (p === '/api/deployments/' + service.id + '/revisions') return json({ items: [rev] });
      if (p === '/api/deployments/' + service.id + '/admission') return json({ policy: { enabled: false, revision: 0 }, metrics: null });
      if (p === '/api/deployments/' + service.id + '/releases') return json({ items: [] });
      if (p === '/api/deployments/' + service.id + '/candidate') return json({ candidate: null });
      if (p === '/api/deployments/' + service.id + '/identity') return json({ id: 'idv-x', state: 'ACTIVE', scopes: { model: true, mcp: 1, sandbox: 1, knowledge: 1, skills: 1 } });
      if (p === '/api/deployments/' + service.id + '/projects') return json({ items: [] });
      if (p === '/api/agents/' + agent.id) return json(agent);
      if (p === '/api/agents/' + agent.id + '/draft') return json({ draft: { mode: 'configured', capabilities: {} } });
      if (p === '/api/agents/' + agent.id + '/versions') return json({ items: [{ id: 'cccccccc-cccc-cccc-cccc-cccccccccccc', seq: 1, mode: 'configured', runtime_kind: 'container', capabilities: {} }] });
      if (p === '/api/agents/' + agent.id + '/publications') return json({ items: [{ id: 'eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee', version_id: 'cccccccc-cccc-cccc-cccc-cccccccccccc', version_seq: 1, state: 'ONLINE' }] });
      if (p === '/api/agents/' + agent.id + '/deployments') return json({ items: [service] });
      if (p === '/api/sessions') return json({ items: [session] });
      if (p === '/api/sessions/' + session.id) return json(session);
      if (p === '/api/sessions/' + session.id + '/turns') return json({ items: sessionTurns });
      if (p === '/api/sessions/' + session.id + '/files') return json({ items: [] });
      if (p === '/api/sessions/' + session.id + '/workspace/artifacts') return json({ items: [] });
      if (p === '/api/tool-sessions') return json({ items: [] });
      if (p === '/api/applications') return json({ items: [] });
      if (p === '/api/model-connections') return json({ items: [{ id: 'ffffffff-ffff-ffff-ffff-ffffffffffff', name: '本地 qwen', provider: 'openai', model: 'qwen2.5-7b', state: 'ACTIVE', model_kind: 'chat' }] });
      if (p === '/api/memory-instances') return json({ items: [] });
      if (p === '/api/mcp/servers') return json({ items: [{ id: 'mcp-crm-1', name: 'CRM MCP', state: 'ACTIVE', tools: [] }] });
      if (p === '/api/usage') return json({ totals: { turn: 1, model_call: 1 }, recent: [] });
      if (p === '/api/usage/services') return json({ items: [{ deployment_id: service.id, name: service.name, service_mode: 'service', turns: 1, model_calls: 1, input_tokens: 22, output_tokens: 2 }], pricing: { input_per_1m: 0, output_per_1m: 0 } });
      if (p === '/api/approvals') return json({ items: [{ id: 'approval-loop-1', kind: 'loop', parent_job_id: 'job-1', state: 'PENDING', payload: { turn_id: 'turn-1', layer: 'loop', reason: 'require_approval', versions: { tenant: 1, platform: 1 } } }] });
      if (p === '/api/ops/overview') return json({ active_turns: 1, jobs: { QUEUED: 1 }, release_pending: 0, runtime_entries: 1, failed: [] });
      if (p.includes('/versions') || p.includes('/publications') || p.includes('/revisions') || p === '/api/vpcs' || p === '/api/mcp/catalog' || p === '/api/sandbox-services/bindable' || p === '/api/skills' || p === '/api/knowledge' || p === '/api/images/deployable' || p === '/api/agent-templates') return json({ items: [] });
      return json({ items: [] });
    });
    await page.addInitScript(() => sessionStorage.setItem('agentone_console_token', 'fixture-token'));
    await page.goto('http://agentone.local/#/overview');
    await page.waitForSelector('.pagehead');
    const shell = await page.evaluate(() => ({
      aside: Math.round(document.querySelector('aside').getBoundingClientRect().width),
      topbar: Math.round(document.querySelector('.topbar').getBoundingClientRect().height),
      brand: document.querySelector('.brand b')?.textContent,
      navRuntime: document.querySelector('[data-route="services"]')?.innerText.trim(),
      primaryBg: getComputedStyle(document.querySelector('.pagehead .actions .btn.primary')).backgroundColor,
      bg: getComputedStyle(document.body).backgroundColor,
      stats: [...document.querySelectorAll('.stats .stat b')].map(x => x.textContent),
    }));
    assert.equal(shell.aside, 184); assert.equal(shell.topbar, 58); assert.equal(shell.brand, 'AgentOne');
    assert.match(shell.navRuntime, /智能体运行时/); assert.equal(shell.primaryBg, 'rgb(230, 0, 18)');
    assert.equal(shell.bg, 'rgb(245, 246, 247)'); assert(shell.stats.includes('1'));
    await page.click('[data-route="services"]');
    await page.waitForSelector('#runtime-rows');
    const list = await page.locator('#view').innerText();
    assert.match(list, /智能体运行时（Runtime）/); assert.match(list, /Cube microVM/);
    assert.match(list, /\/v1\/endpoints\//); assert.match(list, /HTTP \/ MCP \/ A2A/);
    await page.selectOption('#runtime-carrier-filter', 'VM');
    assert.match(await page.locator('#runtime-count').innerText(), /匹配 0 \/ 共 1/);
    await page.selectOption('#runtime-carrier-filter', '');
    await page.click('#create-service');
    await page.waitForSelector('#service-create-form');
    const create = await page.locator('#view').innerText();
    assert.match(create, /基础信息/); assert.match(create, /运行载体与接入/); assert.match(create, /模型与资源绑定/);
    const createLayout = await page.evaluate(() => {
      const form = document.querySelector('.create-form'), head = document.querySelector('.create-head'), view = document.querySelector('#view');
      const cs = getComputedStyle(form);
      return { maxWidth: cs.maxWidth, marginLeft: cs.marginLeft, headMarginLeft: getComputedStyle(head).marginLeft,
               headWidth: Math.round(head.getBoundingClientRect().width), contentWidth: Math.round(view.getBoundingClientRect().width) };
    });
    assert.equal(createLayout.maxWidth, 'none'); assert.equal(createLayout.marginLeft, '0px');
    assert.equal(createLayout.headMarginLeft, '0px'); assert(Math.abs(createLayout.headWidth - createLayout.contentWidth) <= 2);
    await shot(page, 'runtime-create.png');
    await page.goto('http://agentone.local/#/services/' + service.id);
    await page.waitForSelector('.detail-head');
    assert.match(await page.locator('.detail-head').innerText(), /订单运营 Runtime/);
    assert.match(await page.locator('.detail-head').innerText(), /Cube microVM/);
    await page.getByRole('tab', { name: '审批与策略', exact: true }).click();
    const approval = await page.locator('.detail-panel:not([hidden])').innerText();
    assert.match(approval, /策略层：loop/); assert.match(approval, /策略版本：1/); assert.match(approval, /触发原因：require_approval/);
    await shot(page, 'runtime-detail-approval.png');
    await page.click('#runtime-test');
    await page.waitForSelector('#submit-runtime-test');
    assert.match(await page.locator('#modal-root').innerText(), /在线测试/);
    await page.locator('[data-modal-dismiss]').click();

    await page.goto('http://agentone.local/#/sessions/' + session.id);
    await page.waitForSelector('.turn-item');
    const turnUi = await page.evaluate(() => {
      const input = document.querySelector('#turn-input');
      const longBody = document.querySelector('#turn-body-turn-long');
      const shortBody = document.querySelector('#turn-body-turn-short');
      input.focus();
      const styles = getComputedStyle(input);
      return { tag: input.tagName, rows: input.rows, resize: styles.resize, border: styles.borderColor, shadow: styles.boxShadow,
        shortHidden: shortBody.classList.contains('hidden'), longHidden: longBody.classList.contains('hidden'),
        longTag: document.querySelector('[data-turn-toggle="turn-long"] .tag')?.textContent,
        longPreview: document.querySelector('[data-turn-toggle="turn-long"] .turn-preview')?.textContent || '' };
    });
    assert.equal(turnUi.tag, 'TEXTAREA'); assert.equal(turnUi.rows, 3); assert.equal(turnUi.resize, 'vertical');
    assert.equal(turnUi.border, 'rgb(91, 127, 166)'); assert.match(turnUi.shadow, /rgba\(91, 127, 166/);
    assert.equal(turnUi.shortHidden, false); assert.equal(turnUi.longHidden, true);
    assert.match(turnUi.longTag, /长内容/); assert(turnUi.longPreview.length <= 111);
    await page.click('[data-turn-toggle="turn-long"]');
    assert.equal(await page.locator('#turn-body-turn-long').evaluate(el => el.classList.contains('hidden')), false);
    assert.equal(await page.locator('[data-turn-toggle="turn-long"]').getAttribute('aria-expanded'), 'true');
    await page.click('[data-turn-toggle="turn-long"]');
    assert.equal(await page.locator('#turn-body-turn-long').evaluate(el => el.classList.contains('hidden')), true);
    await page.fill('#turn-input', '第一行\n第二行');
    const [turnRequest] = await Promise.all([
      page.waitForRequest(r => r.url().endsWith('/api/sessions/' + session.id + '/turns') && r.method() === 'POST'),
      page.click('#send-turn'),
    ]);
    assert.equal(JSON.parse(turnRequest.postData()).input, '第一行\n第二行');
    await shot(page, 'session-turns.png');

    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto('http://agentone.local/#/services');
    await page.waitForSelector('#runtime-rows');
    const narrow = await page.evaluate(() => ({
      aside: Math.round(document.querySelector('aside').getBoundingClientRect().width),
      overflow: document.documentElement.scrollWidth - window.innerWidth,
      tableScroll: document.querySelector('.table-wrap').scrollWidth - document.querySelector('.table-wrap').clientWidth,
    }));
    assert.equal(narrow.aside, 64); assert(narrow.overflow <= 1); assert(narrow.tableScroll > 0);
    await shot(page, 'runtime-list-narrow.png');

    await page.setViewportSize({ width: 1440, height: 1000 });
    await page.goto('http://agentone.local/#/agents');
    await page.waitForSelector('#new-agent');
    const harnessText = await page.locator('#view').innerText();
    assert(!harnessText.includes('从模板创建'));
    await page.click('#new-agent');
    await page.waitForSelector('#new-name', { state: 'visible' });
    const formGap = await page.evaluate(() => {
      const box = document.querySelector('#new-agent-box');
      return Math.round(box.querySelector('.form-actions').getBoundingClientRect().top - box.querySelector('.formgrid').getBoundingClientRect().bottom);
    });
    assert(formGap >= 12, 'new agent action gap ' + formGap);
    await shot(page, 'agent-harness-new-form.png');

    await page.goto('http://agentone.local/#/policy');
    await page.waitForSelector('#policy-page');
    const policyText = await page.locator('#view').innerText();
    assert.match(policyText, /按域评估/); assert.match(policyText, /资源策略集/); assert.match(policyText, /最严优先/);
    assert.equal(await page.locator('#policy-rules-loop').count(), 0);
    await page.locator('#policy-panel-loop [data-policy-edit]').first().click();
    await page.waitForSelector('#policy-save');
    await page.selectOption('.rule-editor .rule-effect', 'require_approval');
    await page.fill('.rule-editor .rule-reason', '生产 Runtime 启动需审批');
    await page.check(`.rule-editor input[data-group="runtimes"][value="${service.id}"]`);
    await shot(page, 'policy-editor.png');
    await page.click('#policy-save');
    await page.waitForFunction(() => (document.querySelector('#view')?.innerText || '').includes('生效 r1'), null, { timeout: 10000 });
    assert.equal(lastPolicyBody.layer, 'loop'); assert.equal(lastPolicyBody.rules[0].effect, 'require_approval');
    assert.deepEqual(lastPolicyBody.rules[0].when, { 'resource.deployment_id': { in: [service.id] } });
    const activePolicyText = await page.locator('#view').innerText();
    assert.match(activePolicyText, /Runtime：订单运营 Runtime/); assert.match(activePolicyText, /需人工审批/);
    await page.click('[data-policy-set-new="loop"]');
    await page.waitForSelector('#policy-set-name');
    await page.fill('#policy-set-name', 'Runtime 专属审批');
    await page.fill('#policy-set-description', '只作用于订单 Runtime');
    await page.selectOption('.rule-editor .rule-effect', 'require_approval');
    await page.fill('.rule-editor .rule-reason', '专属策略审批');
    await page.fill('#policy-note', 'v1 专属策略');
    await page.click('#policy-save');
    await page.waitForFunction(() => (document.querySelector('#view')?.innerText || '').includes('Runtime 专属审批'), null, { timeout: 10000 });
    assert.equal(lastSetBody.layer, 'loop'); assert.equal(lastSetBody.name, 'Runtime 专属审批');
    assert.equal(lastSetBody.rules[0].effect, 'require_approval');
    await page.click('[data-policy-bind-new="loop"]');
    await page.waitForSelector('#policy-bind-submit');
    await page.selectOption('#bind-target-kind', 'runtime');
    await page.selectOption('#bind-target-id', service.id);
    await page.click('#policy-bind-submit');
    await page.waitForFunction(() => (document.querySelector('#view')?.innerText || '').includes('跟随最新 r1'), null, { timeout: 10000 });
    assert.equal(lastBindBody.layer, 'loop'); assert.equal(lastBindBody.target_kind, 'runtime');
    assert.equal(lastBindBody.target_id, service.id); assert.equal(lastBindBody.policy_set_id, 'pset-local-1');
    const boundText = await page.locator('#view').innerText();
    assert.match(boundText, /Runtime：订单运营 Runtime/); assert.match(boundText, /Runtime 专属审批/); assert.match(boundText, /跟随最新 r1/);
    await page.click('[data-policy-set-meta="pset-local-1"]');
    await page.waitForSelector('#policy-set-meta-name');
    await page.fill('#policy-set-meta-name', 'Runtime 专属审批（更新）');
    await page.fill('#policy-set-meta-description', '更新后的说明');
    await page.click('#policy-set-meta-save');
    await page.waitForFunction(() => (document.querySelector('#view')?.innerText || '').includes('Runtime 专属审批（更新）'), null, { timeout: 10000 });
    assert.equal(lastSetMetaBody.name, 'Runtime 专属审批（更新）');
    await page.selectOption('#policy-explain-kind-loop', 'runtime');
    await page.selectOption('#policy-explain-target-loop', service.id);
    await page.click('[data-policy-explain-run="loop"]');
    await page.waitForFunction(() => (document.querySelector('#policy-explain-result-loop')?.innerText || '').includes('需人工审批'), null, { timeout: 10000 });
    const explainText = await page.locator('#policy-explain-result-loop').innerText();
    assert.match(explainText, /最终结果/); assert.match(explainText, /Runtime 专属审批（更新）/); assert.match(explainText, /命中/); assert.match(explainText, /专属策略审批/);
    assert.equal(lastExplainBody.layer, 'loop'); assert.equal(lastExplainBody.action, 'loop.execute');
    assert.equal(lastExplainBody.resource.deployment_id, service.id);
    await page.click('[data-policy-bind-new="loop"]');
    await page.waitForSelector('#policy-bind-submit');
    await page.selectOption('#bind-target-kind', 'mcp');
    await page.waitForSelector('#bind-mcp-tool-field:not(.hidden)');
    await page.selectOption('#bind-target-id', 'mcp-crm-1');
    await page.selectOption('#bind-target-detail', 'get_ticket');
    await page.click('#policy-bind-submit');
    await page.waitForFunction(() => (document.querySelector('#view')?.innerText || '').includes('工具 get_ticket'), null, { timeout: 10000 });
    assert.equal(lastBindBody.target_kind, 'mcp'); assert.equal(lastBindBody.target_id, 'mcp-crm-1'); assert.equal(lastBindBody.target_detail, 'get_ticket');
    await shot(page, 'policy-center.png');

    await page.goto('http://agentone.local/#/tenant');
    await page.waitForSelector('.tenant-grid');
    const tenantText = await page.locator('#view').innerText();
    assert.match(tenantText, /租户与成员/); assert.match(tenantText, /成员与权限/); assert.match(tenantText, /资源配额/);
    assert.match(tenantText, /在途并发上限/); assert.match(tenantText, /运行限制/); assert.match(tenantText, /单轮输入上限/);
    await page.fill('[data-tenant-limit="input_max_bytes"]', '131072');
    const [limitsResponse] = await Promise.all([
      page.waitForResponse(r => r.url().includes('/api/tenants/t1/limits') && r.request().method() === 'POST'),
      page.click('#tenant-limits-save'),
    ]);
    assert.equal(limitsResponse.status(), 200);
    await page.waitForSelector('.tenant-grid');
    assert.equal(lastTenantLimitsBody.updates.input_max_bytes, 131072);
    const tenantTextAfter = await page.locator('#view').innerText();
    assert.match(tenantTextAfter, /租户与成员/);
    await page.click('#tenant-user-create');
    await page.waitForSelector('#tu-name');
    await page.fill('#tu-name', 'builder-two'); await page.fill('#tu-password', 'Passw0rd!');
    await page.fill('#tu-password2', 'Passw0rd!'); await page.selectOption('#tu-role', 'user');
    await page.click('#tu-submit');
    await page.waitForFunction(() => (document.querySelector('#view')?.innerText || '').includes('builder-two'), null, { timeout: 10000 });
    assert.equal(lastUserBody.username, 'builder-two'); assert.equal(lastUserBody.password, 'Passw0rd!'); assert.equal(lastUserBody.role, 'user');
    const actionGap = await page.evaluate(() => getComputedStyle(document.querySelector('.tenant-detail-head .actions')).gap);
    assert.equal(actionGap, '8px');
    await shot(page, 'tenant-members.png');

    await page.click('#logout');
    await page.waitForSelector('#login:not(.hidden)');
    const loginUi = await page.evaluate(() => ({
      username: !!document.querySelector('#login-username')?.getClientRects().length,
      password: !!document.querySelector('#login-password')?.getClientRects().length,
      tokenCollapsed: !document.querySelector('#login-token')?.checkVisibility(),
      tokenInAdvanced: !!document.querySelector('.login-advanced #login-token'),
    }));
    assert(loginUi.username && loginUi.password && loginUi.tokenCollapsed && loginUi.tokenInAdvanced);
    await shot(page, 'login-account-password.png');
    assert.deepEqual(errors, []);
    fs.mkdirSync(out, { recursive: true });
    console.log('PASS: v8 shell tokens, overview, Runtime list/create aligned/detail/approval metadata, online-test modal, narrow layout, Harness without templates & action spacing, productized policy baseline + sets/bindings + metadata edit + explain preview + MCP tool-level binding, cloud tenant/member creation, account password login UI');
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exit(1); });
async function shot(page, name) { fs.mkdirSync(out, { recursive: true }); await page.screenshot({ path: path.join(out, name), fullPage: true }); }
