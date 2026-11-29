const TOKEN_KEY = 'agentone_console_token';
let TOKEN = sessionStorage.getItem(TOKEN_KEY) || '';
let ME = null;
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const esc = (v) => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const view = $('#view');
let sessionPoll = null;

function toast(msg) {
  const root = $('#toast-root');
  root.innerHTML = `<div class="toast">${esc(msg)}</div>`;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { root.innerHTML = ''; }, 3200);
}
function modal(title, body, actions = '') {
  const root = $('#modal-root');
  root.innerHTML = `<div class="modal"><div class="modal-card"><h2>${esc(title)}</h2><div id="modal-body">${body}</div><div class="modal-actions">${actions}<button class="btn" data-modal-close>关闭</button></div></div></div>`;
  root.querySelector('[data-modal-close]').onclick = () => { root.innerHTML = ''; };
  root.querySelector('.modal').onclick = (e) => { if (e.target.classList.contains('modal')) root.innerHTML = ''; };
  return root;
}
function closeModal() { $('#modal-root').innerHTML = ''; }

async function api(path, opts = {}) {
  const headers = {'Content-Type': 'application/json', ...(opts.headers || {})};
  if (TOKEN) headers.Authorization = 'Bearer ' + TOKEN;
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 15000);
  let res;
  try { res = await fetch(path, {...opts, headers, signal: ctrl.signal}); }
  catch (e) { if (e.name === 'AbortError') throw new Error('请求超时（15s）：' + path); throw e; }
  finally { clearTimeout(timer); }
  const raw = await res.text();
  let data = {};
  try { data = raw ? JSON.parse(raw) : {}; } catch (e) { data = {raw}; }
  if (res.status === 401) { logout(); throw new Error('登录已失效，请重新登录'); }
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}
const get = (path) => api(path);
const post = (path, body = {}) => api(path, {method: 'POST', body: JSON.stringify(body)});
const del = (path) => api(path, {method: 'DELETE'});

function logout() {
  TOKEN = ''; ME = null; sessionStorage.removeItem(TOKEN_KEY);
  $('#app').classList.add('hidden'); $('#login').classList.remove('hidden');
  $('#login-token').value = '';
}
async function boot() {
  if (!TOKEN) return;
  try {
    ME = await get('/api/me');
    $('#who').textContent = ME.username;
    $('#role').textContent = ME.role === 'admin' ? '管理员' : '开发者';
    $('#user-avatar').textContent = (ME.username || 'A').slice(0, 1).toUpperCase();
    $('#admin-group').style.display = ME.role === 'admin' ? '' : 'none';
    $('#admin-nav').style.display = ME.role === 'admin' ? '' : 'none';
    $('#login').classList.add('hidden'); $('#app').classList.remove('hidden');
    const m = await get('/api/model-status').catch(() => ({}));
    $('#model-badge').textContent = m.configured ? '模型：' + m.model : '模型未配置';
    route();
  } catch (e) { logout(); $('#login-error').textContent = e.message; }
}

function nav(name, param = '') {
  const target = '#/' + name + (param ? '/' + encodeURIComponent(param) : '');
  if (location.hash === target) route();
  else location.hash = target;
}
function activeRoute() {
  const raw = (location.hash || '#/overview').replace(/^#\//, '');
  const [pathPart, query] = raw.split('?', 2);
  const bits = pathPart.split('/');
  return {route: bits[0] || 'overview', param: bits[1] ? decodeURIComponent(bits[1]) : '',
          tab: new URLSearchParams(query || '').get('tab') || ''};
}
function setCrumb(text) { $('#crumb').textContent = text; }
function setNav(route) { $$('.navitem').forEach(b => b.classList.toggle('active', b.dataset.route === (route === 'app-experience' ? 'apps' : route))); }

async function route(showLoading = true, soft = false) {
  clearTimeout(sessionPoll);
  if (!soft) closeModal();
  const {route: r, param} = activeRoute();
  setNav(r);
  const before = view.innerHTML;
  // Hold on to the live nodes so a failed navigation can restore the page
  // with its event handlers, not just a copy of the markup.
  const beforeNodes = Array.from(view.childNodes);
  if (showLoading) view.innerHTML = '<div class="loading">加载中…</div>';
  try {
    if (r === 'overview') await renderOverview();
    else if (r === 'agents' && param) await renderAgent(param);
    else if (r === 'agents') await renderAgents();
    else if (r === 'services' && param) await renderService(param);
    else if (r === 'services') await renderServices();
    else if (r === 'sessions' && param) await renderSession(param);
    else if (r === 'sessions') await renderSessions();
    else if (r === 'capabilities') await renderCapabilities();
    else if (r === 'models') await renderModels();
    else if (r === 'memory') await renderMemory();
    else if (r === 'app-experience' && param) await renderAppExperience(param);
    else if (r === 'apps' && param) await renderApp(param);
    else if (r === 'apps') await renderApps();
    else if (r === 'usage') await renderUsage();
    else if (r === 'admin') await renderAdmin();
    else await renderOverview();
  } catch (e) {
    if (soft) { toast('刷新失败，已保留当前页面'); return; }
    const at = new Date().toISOString();
    console.error('console route failed', {at, hash: location.hash, message: e.message});
    const note = `<div class="card" id="route-error"><div class="notice warn">加载失败：${esc(e.message)}<br><span class="tiny">时间 ${esc(at)} · 路径 ${esc(location.hash)}</span></div><div class="row" style="margin-top:10px"><button class="btn" id="retry-route">重试</button><button class="btn" id="dismiss-error">收起提示</button></div></div>`;
    // Keep whatever the user was reading; only replace the placeholder when
    // there is no real content to preserve.
    const restorable = before && !before.includes('class="loading"')
      && !before.includes('id="route-error"') && beforeNodes.length;
    if (restorable) {
      view.innerHTML = note;
      const noteEl = view.firstElementChild;
      view.innerHTML = '';
      if (noteEl) view.appendChild(noteEl);
      beforeNodes.forEach(node => view.appendChild(node));
    } else {
      view.innerHTML = note;
    }
    const retry = $('#retry-route'); if (retry) retry.onclick = () => { $('#route-error')?.remove(); route(); };
    const dismiss = $('#dismiss-error'); if (dismiss) dismiss.onclick = () => $('#route-error')?.remove();
  }
}

function pageHead(title, sub, actions = '') {
  return `<div class="pagehead"><div><h1>${esc(title)}</h1><p class="sub">${esc(sub)}</p></div><div class="actions">${actions}</div></div>`;
}
function empty(text) { return `<div class="empty">${esc(text)}</div>`; }
function statusBadge(s) {
  const ok = ['ACTIVE','ONLINE','SUCCEEDED','RUNNING'].includes(s);
  const warn = ['DEBUG','QUEUED','RECOVERING','PENDING'].includes(s);
  const cls = ok ? 'ok' : warn ? 'warn' : 'gray';
  return `<span class="badge ${cls}">${esc(s || '-')}</span>`;
}
function runtimeLabel(k) { return ({container:'Container', cube:'microVM', vm:'VM'}[k] || k || '-'); }
function modeLabel(m) { return ({configured:'Managed 标准 Loop', byo:'BYO 单文件', byo_image:'BYO 镜像'}[m] || m || '-'); }

function lifecycleActions(kind, item) {
  if (item.state === 'DELETED') return '<span class="small muted">已删除</span>';
  const offline = item.state === 'OFFLINE' || item.state === 'DISABLED';
  const noun = kind === 'applications' ? '停用' : '下线';
  return `<button class="btn small ${offline ? '' : 'danger'}" data-lifecycle-kind="${kind}" data-lifecycle-id="${esc(item.id)}" data-lifecycle-action="${offline ? 'restore' : 'offline'}">${offline ? '恢复' : noun}</button>${offline ? `<button class="btn small danger" data-lifecycle-kind="${kind}" data-lifecycle-id="${esc(item.id)}" data-lifecycle-action="delete">删除</button>` : ''}`;
}
function bindLifecycle(refresh) {
  $$('[data-lifecycle-action]').forEach(button => button.onclick = () => {
    const {lifecycleKind: kind, lifecycleId: id, lifecycleAction: action} = button.dataset;
    const title = action === 'delete' ? '删除资源' : action === 'restore' ? '恢复资源' : kind === 'applications' ? '停用应用' : '下线资源';
    const impact = action === 'delete' ? '删除后不能恢复。历史会话、版本和审计记录保留；仍有引用、活动会话或未释放资源时会拒绝删除。' : action === 'restore' ? (kind === 'applications' ? '恢复应用后需要重新签发凭据，已撤销的凭据不会恢复。' : '恢复后允许新的使用和调用。') : kind === 'applications' ? '立即撤销该应用的全部有效凭据，并阻止新调用。已提交的任务继续完成；恢复后需重新签发凭据。' : ['skills','knowledge'].includes(kind) ? '下线后不能新增绑定。已有智能体版本仍可使用固定的能力版本；能力内容和历史记录保留。' : '下线后阻止新的使用和调用。已提交的任务继续完成，历史记录保留。';
    modal(title, `<p>${impact}</p><div id="lifecycle-error" class="notice warn hidden" role="alert"></div>`, `<button class="btn ${action === 'restore' ? 'primary' : 'danger'}" id="confirm-lifecycle">确认${title}</button>`);
    $('#confirm-lifecycle').onclick = async () => {
      const confirmButton = $('#confirm-lifecycle'); confirmButton.disabled = true;
      try {
        await post(`/api/${kind}/${id}/lifecycle`, {action});
        closeModal(); toast('操作已完成'); await refresh(kind, id, action);
      } catch (e) {
        const error = $('#lifecycle-error');
        if (error) { error.textContent = e.message; error.classList.remove('hidden'); }
      } finally { confirmButton.disabled = false; }
    };
  });
}

async function loadAgentMaps() {
  const agents = (await get('/api/agents')).items || [];
  return {agents, byId: Object.fromEntries(agents.map(a => [a.id, a]))};
}

async function renderOverview() {
  setCrumb('概览');
  const [agents, deployments, sessions, usage] = await Promise.all([
    get('/api/agents'), get('/api/deployments'), get('/api/sessions'), get('/api/usage')
  ]);
  const as = agents.items || [], ds = deployments.items || [], ss = sessions.items || [];
  const active = ds.filter(d => d.state === 'ACTIVE');
  const activeSessions = ss.filter(s => s.state === 'ACTIVE');
  view.innerHTML = pageHead('概览', '智能体从构建、发布到客户接入的运行视图。当前为单区域、单租户受控版本。', '<button class="btn primary" data-nav="agents">创建智能体</button>') +
    `<div class="card" style="margin-bottom:16px"><div class="row between"><h2 style="margin:0">平台范围</h2><span class="badge gray">单区域 · 单租户</span></div><p class="small muted" style="margin:8px 0 0">组织/IAM、计费、多区域、SLA/工单、服务目录等公共云能力在后续批次接入；未实现前不进入主导航，也不提供可点击假入口。</p></div>
    <div class="stats">
      <div class="stat"><span>智能体</span><b>${as.length}</b><small>当前账号可见</small></div>
      <div class="stat"><span>智能体服务</span><b>${active.length}</b><small>ACTIVE 服务</small></div>
      <div class="stat"><span>活动会话</span><b>${activeSessions.length}</b><small>共 ${ss.length} 个会话</small></div>
      <div class="stat"><span>轮次用量</span><b>${(usage.totals || {}).turn || 0}</b><small>平台真实计数</small></div>
    </div>
    <div class="grid g2">
      <div class="card"><div class="row between"><h2>最近服务</h2><span class="link small" data-nav="services">查看全部</span></div>
        ${active.length ? `<table class="table"><thead><tr><th>服务</th><th>当前修订</th><th>状态</th><th>操作</th></tr></thead><tbody>${active.slice(0,6).map(d => `<tr><td><b>${esc(d.name)}</b><div class="tiny muted">${esc((agents.byId || {})[d.agent_id]?.name || '智能体')}</div></td><td>r${d.generation}</td><td>${statusBadge(d.state)}</td><td><span class="link" data-nav="services" data-id="${d.id}">查看</span></td></tr>`).join('')}</tbody></table>` : empty('还没有服务。先发布智能体版本，再创建智能体服务。')}
      </div>
      <div class="card"><h2>快速开始</h2><div class="list">
        <div class="listrow"><div><b>创建智能体</b><span>Managed 标准 Loop、BYO 单文件或 BYO 镜像</span></div><span class="link" data-nav="agents">开始</span></div>
        <div class="listrow"><div><b>创建服务</b><span>从不可变版本获得稳定调用入口</span></div><span class="link" data-nav="services">查看</span></div>
        <div class="listrow"><div><b>接入客户应用</b><span>服务端凭据 + 最终用户断言</span></div><span class="link" data-nav="apps">开始</span></div>
      </div></div>
    </div>`;
  bindNav();
}

async function renderAgents() {
  setCrumb('智能体');
  const {agents} = await loadAgentMaps();
  view.innerHTML = pageHead('智能体', '智能体资产拥有多个版本；版本由智能体服务选择并提供稳定调用入口。', '<button class="btn primary" id="new-agent">创建智能体</button>') +
    `<div class="card hidden" id="new-agent-box" style="margin-bottom:16px"><h2>新建智能体</h2><div class="formgrid"><div class="field"><label>名称</label><input class="input" id="new-name" placeholder="例如：销售分析助手"></div><div class="field"><label>运行实例类型</label><select class="select" id="new-kind"><option value="container">Container</option><option value="cube">microVM</option><option value="vm">VM</option></select></div></div><button class="btn primary" id="create-agent">创建并编辑</button></div>
    <div class="card">${agents.length ? `<table class="table"><thead><tr><th>名称</th><th>运行实例</th><th>状态</th><th>操作</th></tr></thead><tbody>${agents.map(a => `<tr><td><b>${esc(a.name)}</b></td><td>${runtimeLabel(a.runtime_kind)}</td><td>${statusBadge(a.state || 'ACTIVE')}</td><td><div class="actions"><button class="btn small" data-edit="${a.id}">编辑</button>${lifecycleActions('agents', a)}</div></td></tr>`).join('')}</tbody></table>` : empty('还没有智能体。从“创建智能体”开始。')}</div>`;
  $('#new-agent').onclick = () => $('#new-agent-box').classList.toggle('hidden');
  $('#create-agent').onclick = async () => {
    const name = $('#new-name').value.trim();
    if (!name) return toast('请输入名称');
    try {
      const d = await post('/api/agents', {name, runtime_kind: $('#new-kind').value, spec: {}});
      nav('agents', d.id);
    } catch (e) { toast(e.message); }
  };
  $$('[data-edit]').forEach(b => b.onclick = () => nav('agents', b.dataset.edit));
  bindLifecycle(() => renderAgents());
  bindNav();
}

async function capabilityOptions() {
  const out = {skills: [], knowledge: [], mcp: {tools: []}};
  try {
    const skills = (await get('/api/skills')).items || [];
    for (const s of skills.filter(s => s.state === 'ACTIVE')) {
      const vs = (await get(`/api/skills/${s.id}/versions`)).items || [];
      for (const v of vs.filter(v => v.state === 'ACTIVE')) out.skills.push({id: v.id, label: `${s.name} · v${v.seq || v.revision || '?'}`, state: v.state});
    }
  } catch (e) {}
  try {
    const kn = (await get('/api/knowledge')).items || [];
    for (const k of kn.filter(k => k.state === 'ACTIVE')) {
      const vs = (await get(`/api/knowledge/${k.id}/versions`)).items || [];
      for (const v of vs.filter(v => v.state === 'ACTIVE')) out.knowledge.push({id: v.id, label: `${k.title} · v${v.seq || '?'}`, state: v.state});
    }
  } catch (e) {}
  try { out.mcp = await get('/api/mcp/service'); } catch (e) {}
  return out;
}

async function renderAgent(id) {
  setCrumb('智能体');
  const [agent, draftResp, versionsResp, publicationsResp, deploymentsResp, options] = await Promise.all([
    get('/api/agents/' + id), get('/api/agents/' + id + '/draft'),
    get('/api/agents/' + id + '/versions'), get('/api/agents/' + id + '/publications'),
    get('/api/agents/' + id + '/deployments'), capabilityOptions()
  ]);
  const draft = draftResp.draft || {};
  const versions = versionsResp.items || [];
  const pubs = publicationsResp.items || [];
  const deps = deploymentsResp.items || [];
  const caps = draft.capabilities || {};
  const memory = caps.memory || {};
  const tools = caps.tools || {};
  const mcp = caps.mcp || {};
  const loop = caps.loop || {};
  const skillIds = caps.skill_version_ids || [];
  const knIds = caps.knowledge_version_ids || [];
  for (const [list, ids] of [[options.skills, skillIds], [options.knowledge, knIds]]) {
    ids.filter(id => !list.some(o => o.id === id)).forEach(id => list.push({id, label:'已下线或不可用 · ' + id.slice(0,8)}));
  }
  const liveVersions = versions.filter(v => !v.debug);
  const latest = liveVersions.length ? liveVersions[liveVersions.length - 1] : null;
  const pubByVersion = {};
  for (const p of pubs) if (p.state !== 'DELETED') pubByVersion[p.version_id] = p;
  view.innerHTML = pageHead(agent.name, '配置智能体，调试草稿，再发布版本并部署服务。',
      `<button class="btn" id="back-agents">返回列表</button><button class="btn" id="debug">调试</button><button class="btn primary" id="save">保存草稿</button>`) +
    `<div class="tabs" id="agent-tabs" role="tablist" aria-label="智能体编辑分区"><button class="tab active" role="tab" aria-selected="true" tabindex="0" data-tab="basic">基础信息</button><button class="tab" role="tab" aria-selected="false" tabindex="-1" data-tab="runtime">运行装配</button><button class="tab" role="tab" aria-selected="false" tabindex="-1" data-tab="capabilities">能力绑定</button><button class="tab" role="tab" aria-selected="false" tabindex="-1" data-tab="versions">版本与发布</button><button class="tab" role="tab" aria-selected="false" tabindex="-1" data-tab="services">服务</button><button class="tab" role="tab" aria-selected="false" tabindex="-1" data-tab="debug">调试</button></div>
     <div class="agent-editor">
        <div class="card" id="sec-basic"><h2>基础信息</h2><div class="formgrid">
          <div class="field"><label>名称</label><input class="input" value="${esc(agent.name)}" readonly></div>
          <div class="field"><label>运行实例类型</label><select class="select" id="runtime"><option value="container" ${agent.runtime_kind==='container'?'selected':''}>Container</option><option value="cube" ${agent.runtime_kind==='cube'?'selected':''}>microVM</option><option value="vm" ${agent.runtime_kind==='vm'?'selected':''}>VM</option></select><div class="hint">实例按执行创建，不是常驻副本。</div></div>
          <div class="field"><label>接入方式</label><select class="select" id="mode"><option value="configured" ${draft.mode==='configured'?'selected':''}>Managed 标准 Loop</option><option value="byo" ${draft.mode==='byo'?'selected':''}>BYO 单文件 Python</option><option value="byo_image" ${draft.mode==='byo_image'?'selected':''}>BYO 固定镜像</option></select></div>
        </div></div>
        <div class="card" id="sec-mode"><h2>指令与代码</h2>
          <div id="configured-box" class="${draft.mode==='byo'||draft.mode==='byo_image'?'hidden':''}"><div class="field"><label>系统指令</label><textarea class="textarea" id="system">${esc(draft.system_prompt || '')}</textarea></div></div>
          <div id="byo-box" class="${draft.mode==='byo'?'':'hidden'}"><div class="field"><label>Python 单文件（实现 execute(context, call)）</label><textarea class="textarea" id="source">${esc(draft.source || '')}</textarea></div></div>
          <div id="image-box" class="${draft.mode==='byo_image'?'':'hidden'}"><div class="formgrid"><div class="field"><label>镜像引用</label><input class="input" id="image-ref" value="${esc(draft.image_ref || '')}" placeholder="allowlist 中的固定镜像"></div><div class="field"><label>镜像 digest</label><input class="input" id="image-digest" value="${esc(draft.image_digest || '')}" placeholder="sha256:..."></div></div><div class="hint">固定镜像 + digest；不接受任意地址。</div></div>
        </div>
        <div class="card" id="sec-cap"><h2>能力绑定</h2>
          <div class="cap"><div><b>Memory</b><span>会话与长期记忆；按应用/最终用户隔离</span></div><div class="row"><label class="chip"><input type="checkbox" id="mem-session" ${memory.session?'checked':''}> 会话</label><label class="chip"><input type="checkbox" id="mem-long" ${memory.long_term?'checked':''}> 长期</label><label class="chip"><input type="checkbox" id="mem-auto" ${memory.auto_extract?'checked':''}> 自动抽取候选</label><label>抽取范围 <select class="select" id="mem-scope"><option value="long_term" ${memory.scope !== 'session'?'selected':''}>长期</option><option value="session" ${memory.scope === 'session'?'selected':''}>会话</option></select></label></div></div>
          <div class="cap"><div><b>Skills</b><span>选择已发布技能版本</span></div><select class="select" id="skill-ids" multiple size="4" style="max-width:260px">${options.skills.map(o => `<option value="${o.id}" ${skillIds.includes(o.id)?'selected':''}>${esc(o.label)}</option>`).join('')}</select></div>
          <div class="cap"><div><b>Knowledge</b><span>选择知识版本</span></div><select class="select" id="kn-ids" multiple size="4" style="max-width:260px">${options.knowledge.map(o => `<option value="${o.id}" ${knIds.includes(o.id)?'selected':''}>${esc(o.label)}</option>`).join('')}</select></div>
          <div class="cap"><div><b>固定 MCP</b><span>只读工具</span></div><div class="row">${(options.mcp.tools || []).map(t => `<label class="chip"><input type="checkbox" class="mcp-tool" value="${esc(t)}" ${((mcp.tools||[]).includes(t))?'checked':''}> ${esc(t)}</label>`).join('') || '<span class="small muted">未发现固定 MCP 工具</span>'}</div></div>
          <div class="cap"><div><b>代码 / Browser 工具</b><span>固定镜像与 allowlist</span></div><div class="row"><label class="chip"><input type="checkbox" id="tool-code" ${tools.code?'checked':''}> 代码工具</label><label class="chip"><input type="checkbox" id="tool-browser" ${tools.browser?'checked':''}> Browser 工具</label></div></div>
        </div>
        <div class="card" id="sec-model"><h2>模型与策略</h2><dl class="kv"><dt>模型连接</dt><dd>平台统一连接（只读）</dd><dt>网络策略</dt><dd>平台统一受控出口（只读）</dd><dt>数据范围</dt><dd>会话工作区；按 owner/应用/最终用户隔离</dd></dl><div class="notice" style="margin-top:10px">模型连接和网络策略是平台级配置，不是每个版本独立可编辑的字段。</div></div>
        <div class="card" id="sec-loop"><h2>Loop 预算</h2>
          <div class="formgrid">
            <div class="field"><label for="loop-steps">最大步骤数</label><input class="input" id="loop-steps" type="number" min="1" max="12" value="${esc(loop.max_steps ?? 6)}"></div>
            <div class="field"><label for="loop-model">最大模型调用数</label><input class="input" id="loop-model" type="number" min="1" max="24" value="${esc(loop.max_model_calls ?? 6)}"></div>
            <div class="field"><label for="loop-tools">最大工具调用数</label><input class="input" id="loop-tools" type="number" min="1" max="64" value="${esc(loop.max_tool_calls ?? 12)}"></div>
            <div class="field"><label for="loop-timeout">超时秒数</label><input class="input" id="loop-timeout" type="number" min="30" max="7200" placeholder="平台默认" value="${esc(loop.timeout_seconds ?? '')}"></div>
          </div>
        </div>
        <div class="card" id="sec-versions"><h2>版本与发布</h2><div class="small muted">“保存为新版本”只创建不可变版本；在版本行点“发布”后才进入 ONLINE，之后才能部署服务。</div><div class="row" style="margin-top:10px"><button class="btn primary" id="create-version">保存为新版本</button></div><div id="version-msg" class="small muted" style="margin-top:8px"></div>
          ${liveVersions.length ? `<table class="table" style="margin-top:12px"><thead><tr><th>版本</th><th>方式</th><th>发布状态</th><th>操作</th></tr></thead><tbody>${liveVersions.map(v => { const pub = pubByVersion[v.id]; return `<tr><td>v${v.seq}</td><td>${esc(modeLabel(v.mode))}</td><td>${pub ? statusBadge(pub.state) : '<span class="badge gray">未发布</span>'}</td><td>${pub ? `<div class="actions">${pub.state === 'ONLINE' ? `<button class="btn small" data-deploy="${pub.id}">部署服务</button>` : ''}${lifecycleActions('publications', pub)}</div>` : `<button class="btn small" data-publish="${v.id}">发布</button>`}</td></tr>`; }).join('')}</tbody></table>` : '<div class="small muted" style="margin-top:10px">还没有版本。</div>'}
          ${versions.some(v=>v.debug) ? '<div class="small muted" style="margin-top:8px">调试快照不列入普通版本。</div>' : ''}
        </div>
        <div class="card" id="sec-services"><h2>服务</h2>${deps.length ? `<div class="list">${deps.map(d => `<div class="listrow"><div><b>${esc(d.name)}</b><span>r${d.generation} · v${versions.find(v=>v.id===d.active_version_id)?.seq || '?'} · ${d.state}</span></div><div class="actions"><button class="btn small" data-service="${d.id}">详情</button><button class="btn small" data-session="${d.id}" ${d.state !== 'ACTIVE' ? 'disabled' : ''}>新会话</button></div></div>`).join('')}</div>` : '<div class="small muted">还没有服务。先发布版本，再部署服务。</div>'}</div>
        <div class="card" id="sec-debug"><h2>调试草稿</h2><p class="muted">保存当前配置并创建独立调试会话，验证指令、代码和能力绑定。</p><div class="notice">调试快照不会发布为正式版本，也不会切换现有服务。</div><div class="row" style="margin-top:20px"><button class="btn primary" id="tab-debug">保存并开始调试</button></div></div>
     </div>`;
  bindNav();
  view.querySelector('.pagehead').classList.add('agent-editor-head');
  const tabMap = {basic:['sec-basic'], runtime:['sec-mode','sec-model','sec-loop'], capabilities:['sec-cap'], versions:['sec-versions'], services:['sec-services'], debug:['sec-debug']};
  const tabEls = $$('#agent-tabs [data-tab]');
  for (const [name, ids] of Object.entries(tabMap)) {
    const panel = document.createElement('section');
    panel.id = 'agent-panel-' + name;
    panel.className = 'agent-panel';
    panel.setAttribute('role', 'tabpanel');
    panel.setAttribute('aria-labelledby', 'agent-tab-' + name);
    panel.tabIndex = 0;
    document.querySelector('.agent-editor').append(panel);
    ids.forEach(id => panel.append(document.getElementById(id)));
  }
  const showTab = (name) => {
    if (!Object.hasOwn(tabMap, name)) name = 'basic';
    const keys = tabMap[name];
    $$('.agent-panel').forEach(panel => { panel.hidden = panel.id !== 'agent-panel-' + name; });
    ['sec-basic','sec-mode','sec-cap','sec-model','sec-loop','sec-versions','sec-services','sec-debug'].forEach(k => {
      const el = document.getElementById(k); if (el) el.classList.toggle('hidden', !keys.includes(k));
    });
    tabEls.forEach(b => {
      const active = b.dataset.tab === name;
      b.classList.toggle('active', active);
      b.setAttribute('aria-selected', active ? 'true' : 'false');
      b.tabIndex = active ? 0 : -1;
      b.id = 'agent-tab-' + b.dataset.tab;
      b.setAttribute('aria-controls', 'agent-panel-' + b.dataset.tab);
    });
    tabEls.find(b => b.dataset.tab === name)?.scrollIntoView({block:'nearest', inline:'nearest'});
    const baseHash = location.hash.split('?')[0];
    history.replaceState(null, '', baseHash + (name === 'basic' ? '' : '?tab=' + name));
  };
  tabEls.forEach((b, i) => {
    b.onclick = () => showTab(b.dataset.tab);
    b.onkeydown = (e) => {
      let next = null;
      if (e.key === 'ArrowRight') next = tabEls[(i + 1) % tabEls.length];
      else if (e.key === 'ArrowLeft') next = tabEls[(i - 1 + tabEls.length) % tabEls.length];
      else if (e.key === 'Home') next = tabEls[0];
      else if (e.key === 'End') next = tabEls[tabEls.length - 1];
      if (next) {
        e.preventDefault();
        next.focus();
        showTab(next.dataset.tab);
      }
    };
  });
  showTab(new URLSearchParams((location.hash.split('?')[1] || '')).get('tab') || 'basic');
  $('#back-agents').onclick = () => nav('agents');
  const mode = $('#mode');
  const syncMode = () => {
    $('#configured-box').classList.toggle('hidden', mode.value !== 'configured');
    $('#byo-box').classList.toggle('hidden', mode.value !== 'byo');
    $('#image-box').classList.toggle('hidden', mode.value !== 'byo_image');
  };
  mode.onchange = syncMode; syncMode();
  const payload = () => {
    const mcpTools = $$('.mcp-tool').filter(x => x.checked).map(x => x.value);
    return {
      mode: mode.value, runtime_kind: $('#runtime').value,
      system_prompt: $('#system')?.value || '', source: $('#source')?.value || '',
      image_ref: $('#image-ref')?.value || '', image_digest: $('#image-digest')?.value || '',
      capabilities: {
        memory: {session: $('#mem-session').checked, long_term: $('#mem-long').checked,
                 auto_extract: $('#mem-auto').checked, scope: $('#mem-scope').value},
        skill_version_ids: $$('#skill-ids option:checked').map(x => x.value),
        knowledge_version_ids: $$('#kn-ids option:checked').map(x => x.value),
        mcp: mcpTools.length ? {service: options.mcp.id || 'runtime-docs-v1', tools: mcpTools} : {},
        tools: {code: $('#tool-code').checked, browser: $('#tool-browser').checked},
        loop: {max_steps: Number($('#loop-steps').value), max_model_calls: Number($('#loop-model').value),
               max_tool_calls: Number($('#loop-tools').value),
               ...($('#loop-timeout').value ? {timeout_seconds: Number($('#loop-timeout').value)} : {})}
      }
    };
  };
  const save = async () => {
    await post(`/api/agents/${id}/draft`, payload());
    toast('草稿已保存');
  };
  $('#save').onclick = () => save().catch(e => toast(e.message));
  $('#create-version').onclick = async () => {
    try { await save(); const v = await post(`/api/agents/${id}/versions`, {}); toast(`已创建 v${v.seq}，请在版本行点“发布”`); nav('agents', id); }
    catch (e) { $('#version-msg').textContent = e.message; }
  };
  $$('[data-publish], [data-deploy]').forEach(b => { b.disabled = !!agent.state && agent.state !== 'ACTIVE'; if (b.disabled) b.title = '请先恢复智能体'; });
  $$('[data-publish]').forEach(b => b.onclick = async () => {
    try { await post(`/api/agents/${id}/publications`, {version_id: b.dataset.publish}); toast('已发布'); nav('agents', id); }
    catch (e) { toast(e.message); }
  });
  $$('[data-deploy]').forEach(b => b.onclick = async () => {
    try {
      const [models, instances] = await Promise.all([
        get('/api/model-connections'), get('/api/memory-instances')
      ]);
      modal('部署服务', '<div class="field"><label for="service-name">服务名称</label>' +
        '<input class="input" id="service-name" value="生产服务"></div>' +
        serviceModelField(models.items || []) + memoryInstanceField(instances.items || []), '<button class="btn primary" id="deploy-service">部署</button>');
      $('#deploy-service').onclick = async () => {
        const name = $('#service-name').value.trim();
        if (!name) return toast('请输入服务名称');
        const button = $('#deploy-service');
        button.disabled = true;
        try {
          const d = await post(`/api/agents/${id}/deployments`, {
            publication_id: b.dataset.deploy, name, model_connection_id: $('#service-model').value || null,
            memory_instance_id: $('#service-memory').value || null
          });
          closeModal();
          toast('服务已创建');
          nav('services', d.id);
        } catch (e) { toast(e.message); }
        finally { button.disabled = false; }
      };
    } catch (e) { toast(e.message); }
  });
  $$('[data-service]').forEach(b => b.onclick = () => nav('services', b.dataset.service));
  $$('[data-session]').forEach(b => b.onclick = async () => {
    try { const s = await post(`/api/deployments/${b.dataset.session}/sessions`, {title: '控制台会话'}); nav('sessions', s.id); }
    catch (e) { toast(e.message); }
  });
  const doDebug = async () => {
    try { await save(); const d = await post(`/api/agents/${id}/debug`, {}); nav('sessions', d.session_id); }
    catch (e) { toast(e.message); }
  };
  $('#debug').disabled = agent.state && agent.state !== 'ACTIVE';
  $('#tab-debug').disabled = agent.state && agent.state !== 'ACTIVE';
  $('#create-version').disabled = agent.state && agent.state !== 'ACTIVE';
  bindLifecycle(() => renderAgent(id));
  $('#debug').onclick = doDebug;
  if ($('#tab-debug')) $('#tab-debug').onclick = doDebug;
}

async function renderServices() {
  setCrumb('智能体服务');
  const [{agents, byId}, deployments, sessions] = await Promise.all([loadAgentMaps(), get('/api/deployments'), get('/api/sessions')]);
  const ds = (deployments.items || []).filter(d => d.state !== 'DELETED');
  view.innerHTML = pageHead('智能体服务', '服务通过修订引用智能体版本，并提供稳定调用入口；运行实例按执行创建。', '<button class="btn" data-nav="agents">从智能体创建</button>') +
    `<div class="card">${ds.length ? `<table class="table"><thead><tr><th>服务</th><th>智能体</th><th>当前修订</th><th>状态</th><th>操作</th></tr></thead><tbody>${ds.map(d => `<tr><td><b>${esc(d.name)}</b></td><td>${esc(byId[d.agent_id]?.name || '-')}</td><td>r${d.generation}</td><td>${statusBadge(d.state)}</td><td><div class="actions"><button class="btn small" data-service="${d.id}">详情</button>${lifecycleActions('deployments', d)}</div></td></tr>`).join('')}</tbody></table>` : empty('还没有服务。先从智能体发布版本并创建服务。')}</div>`;
  $$('[data-service]').forEach(b => b.onclick = () => nav('services', b.dataset.service));
  bindLifecycle(() => renderServices());
  bindNav();
}

function serviceModelField(models, selected = null) {
  const active = models.filter(model => model.state === 'ACTIVE' && model.model_kind !== 'embedding');
  const unavailable = selected && !active.some(model => model.id === selected);
  const options = active.map(model =>
    `<option value="${esc(model.id)}" ${model.id === selected ? 'selected' : ''}>${esc(model.name)} · ${esc(model.model)}</option>`
  ).join('');
  return `<div class="field"><label for="service-model">推理模型</label>
    <select class="select" id="service-model">
      <option value="">平台默认模型</option>
      ${unavailable ? '<option value="' + esc(selected) + '" selected>当前连接不可用</option>' : ''}
      ${options}
    </select></div>`;
}

function memoryInstanceField(instances, selected = null) {
  return `<div class="field"><label for="service-memory">Memory 实例</label>
    <select class="select" id="service-memory"><option value="">不绑定实例</option>
    ${instances.map(instance => `<option value="${esc(instance.id)}" ${instance.id === selected ? 'selected' : ''}>${esc(instance.name)} · ${esc(instance.engine)}</option>`).join('')}
    </select></div>`;
}

async function renderService(id) {
  setCrumb('智能体服务');
  const [d, revisions, apps, sessions, publications, models, instances] = await Promise.all([
    get('/api/deployments/' + id), get('/api/deployments/' + id + '/revisions'),
    get('/api/applications'), get('/api/sessions'), get('/api/agents/' + (await get('/api/deployments/' + id)).agent_id + '/publications'), get('/api/model-connections'), get('/api/memory-instances')
  ]);
  const agent = await get('/api/agents/' + d.agent_id);
  const allVersions = await get('/api/agents/' + d.agent_id + '/versions').catch(() => ({items: []}));
  const activeVersion = (allVersions.items || []).find(v => v.id === d.active_version_id);
  const revs = revisions.items || [];
  const bound = [];
  await Promise.all((apps.items || []).map(async app => {
    const list = await get(`/api/applications/${app.id}/deployments`).catch(() => ({items: []}));
    if ((list.items || []).some(x => x.id === id)) bound.push(app);
  }));
  const serviceSessions = (sessions.items || []).filter(s => s.deployment_id === id);
  const activeSessions = serviceSessions.filter(s => s.state === 'ACTIVE');
  const current = revs[0] || null;
  view.innerHTML = pageHead(d.name, '服务拥有修订历史，引用智能体版本并提供稳定 Endpoint；不是版本的从属对象。',
    `<button class="btn" id="back-services">返回列表</button>${lifecycleActions('deployments', d)}<button class="btn" id="new-session">新会话</button><button class="btn" id="switch">切换版本或模型</button>`) +
    `<div class="stats"><div class="stat"><span>当前修订</span><b>r${d.generation}</b><small>绑定 v${current?.version_seq || '?'}</small></div>
      <div class="stat"><span>调用入口</span><b class="small" style="font-size:13px;word-break:break-all">/v1/endpoints/${id}</b><small>稳定路径</small></div>
      <div class="stat"><span>客户应用</span><b>${bound.length}</b><small>已绑定应用</small></div>
      <div class="stat"><span>运行实例</span><b>0</b><small>当前无执行 · 空闲不等于故障</small></div></div>
     <div class="notice" style="margin-bottom:16px">调用入口由平台 Endpoint/网络策略提供；公网域名、私网接入、自定义域名、流量治理与 SLA 监控尚未启用。</div>
     <div class="card" style="margin-bottom:16px"><h2>版本信息</h2><dl class="kv"><dt>当前版本</dt><dd>${activeVersion ? 'v' + activeVersion.seq : '未知'}</dd><dt>接入方式</dt><dd>${esc(modeLabel(activeVersion?.mode || 'configured'))}</dd><dt>运行实例</dt><dd>${esc(runtimeLabel(activeVersion?.runtime_kind || d.runtime_kind || 'container'))}</dd>${activeVersion?.image_ref ? `<dt>镜像</dt><dd class="mono">${esc(activeVersion.image_ref)}</dd><dt>镜像 digest</dt><dd class="mono">${esc(activeVersion.image_digest || '-')}</dd>` : ''}</dl></div>
     <div class="grid g2"><div class="card"><h2>修订与回滚</h2>${revs.length ? `<table class="table"><thead><tr><th>修订</th><th>版本</th><th>动作</th><th>时间</th><th></th></tr></thead><tbody>${revs.map(r => `<tr><td>r${r.generation}${r.generation===d.generation?' <span class="badge ok">当前</span>':''}</td><td>v${r.version_seq || '?'}</td><td>${esc(r.action)}</td><td>${new Date(r.created_at).toLocaleString()}</td><td>${r.generation!==d.generation?`<button class="btn small" data-rollback="${r.publication_id}" data-gen="${r.generation}">回退</button>`:''}</td></tr>`).join('')}</tbody></table>` : empty('暂无修订历史。')}</div>
      <div class="card"><h2>调用入口</h2><pre class="codebox">POST /v1/endpoints/${id}/sessions
Authorization: Bearer &lt;应用凭据&gt;
X-AgentOne-End-User: &lt;最终用户&gt;</pre><div class="small muted" style="margin-top:8px">应用凭据只放客户后端；浏览器不保存。</div><div class="divider"></div><dl class="kv"><dt>当前版本</dt><dd>v${current?.version_seq || '?'}</dd><dt>客户应用</dt><dd>${bound.map(a => esc(a.name)).join('、') || '未绑定'}</dd><dt>活动会话</dt><dd>${activeSessions.length}</dd></dl></div></div>
     <div class="card" style="margin-top:16px"><h2>运行实例</h2><div class="notice">运行实例按执行创建、完成后回收。当前没有独立实例清单；零实例不表示故障，也不承诺常驻副本或弹性能力。</div></div>`;
  $('#new-session').disabled = d.state !== 'ACTIVE';
  $('#switch').disabled = d.state !== 'ACTIVE';
  bindLifecycle((kind, resource, action) => action === 'delete' ? nav('services') : renderService(id));
  $('#back-services').onclick = () => nav('services');
  $('#new-session').onclick = async () => { try { const s = await post(`/api/deployments/${id}/sessions`, {title: '服务会话'}); nav('sessions', s.id); } catch (e) { toast(e.message); } };
  const switchTo = async (pub, gen, modelConnection, memoryInstance) => {
    const reason = prompt('切换说明（可选）', gen ? `回退到 r${gen}` : '切换到新版本');
    if (reason === null) return;
    try { await post(`/api/deployments/${id}`, {action: 'switch', publication_id: pub, reason, model_connection_id: modelConnection, memory_instance_id: memoryInstance}); toast('服务修订已写入'); nav('services', id); }
    catch (e) { toast(e.message); }
  };
  $$('[data-rollback]').forEach(b => { b.disabled = d.state !== 'ACTIVE'; if (b.disabled) b.title = '请先恢复服务'; });
  $$('[data-rollback]').forEach(b => b.onclick = () => {
    const revision = revs.find(r => r.generation === Number(b.dataset.gen));
    if (revision) switchTo(revision.publication_id, revision.generation, revision.model_connection_id ?? null, revision.memory_instance_id ?? null);
  });
  $('#switch').onclick = () => {
    const pubs = (publications.items || []).filter(p => p.state === 'ONLINE');
    if (!pubs.length) return toast('没有可切换的 ONLINE 发布');
    const grouped = new Map();
    for (const p of pubs) {
      const list = grouped.get(p.version_seq) || [];
      list.push(p); grouped.set(p.version_seq, list);
    }
    const opts = [...grouped.entries()].sort((a,b) => a[0]-b[0]).map(([seq,list]) => {
      const latest = list[list.length - 1];
      const selected = list.find(pub => pub.id === d.publication_id) || latest;
      return `<option value="${selected.id}" ${selected.id === d.publication_id ? 'selected' : ''}>v${seq}${list.length > 1 ? ` · ${list.length} 条发布记录` : ''}</option>`;
    }).join('');
    modal('切换服务版本', `<div class="field"><label>选择发布版本</label><select class="select" id="switch-pub">${opts}</select><div class="hint">切换会写入新的不可变服务修订；已有会话保持原版本和模型。</div></div>${serviceModelField(models.items || [], current?.model_connection_id)}${memoryInstanceField(instances.items || [], current?.memory_instance_id)}`, '<button class="btn primary" id="do-switch">确认切换</button>');
    $('#do-switch').onclick = () => { const pub = $('#switch-pub').value; const connection = $('#service-model').value || null; const memory = $('#service-memory').value || null; closeModal(); switchTo(pub, null, connection, memory); };
  };
}

async function renderSessions() {
  setCrumb('会话与执行');
  const [sessions, agents] = await Promise.all([get('/api/sessions'), loadAgentMaps()]);
  const items = sessions.items || [];
  view.innerHTML = pageHead('会话与执行', '按服务、客户应用、最终用户查看会话；执行证据、产物和取消操作在同一处完成。',
    '<input class="input" id="session-search" placeholder="搜索会话 / 最终用户" style="max-width:260px">') +
    `<div class="card">${items.length ? `<table class="table"><thead><tr><th>会话</th><th>智能体 / 版本</th><th>范围</th><th>状态</th><th>创建</th><th></th></tr></thead><tbody id="session-rows">${items.map(s => `<tr data-search="${esc((s.title||'')+' '+(s.end_user_id||'')+' '+s.id)}"><td><b>${esc(s.title || '会话 ' + s.id.slice(0,6))}</b><div class="tiny muted">${esc(s.id.slice(0,8))}</div></td><td>${esc(agents.byId[s.agent_id]?.name || '-')}<div class="tiny muted">v${s.version_seq || '?'}</div></td><td>${s.application_id ? '客户应用' : '开发者'}<div class="tiny muted">${esc(s.end_user_id || '')}</div></td><td>${statusBadge(s.state)}</td><td>${new Date(s.created_at).toLocaleString()}</td><td><button class="btn small" data-session="${s.id}">打开</button></td></tr>`).join('')}</tbody></table>` : empty('还没有会话。从智能体调试或服务创建会话。')}</div>`;
  $('#session-search').oninput = e => { const q = e.target.value.toLowerCase(); $$('#session-rows tr').forEach(tr => tr.style.display = (tr.dataset.search || '').toLowerCase().includes(q) ? '' : 'none'); };
  $$('[data-session]').forEach(b => b.onclick = () => nav('sessions', b.dataset.session));
}

async function renderSession(id) {
  setCrumb('会话与执行');
  const session = await get('/api/sessions/' + id);
  const [turns, files, versions, approvals] = await Promise.all([
    get('/api/sessions/' + id + '/turns'), get('/api/sessions/' + id + '/files'),
    get('/api/agents/' + session.agent_id + '/versions'),
    get('/api/approvals?state=PENDING').catch(() => ({items: []}))
  ]);
  const ts = turns.items || [];
  const versionSeq = (versions.items || []).find(v => v.id === session.version_id)?.seq;
  const fs = files.items || [];
  view.innerHTML = pageHead('会话 ' + id.slice(0, 8), `服务版本 ${versionSeq ? 'v' + versionSeq : session.version_id.slice(0,6)} · ${session.state} · ${session.application_id ? '客户应用 / ' + (session.end_user_id || '最终用户') : '开发者会话'}`,
    `<button class="btn" id="back-sessions">返回列表</button>${session.state === 'ACTIVE' ? '<button class="btn danger" id="close-session">关闭会话</button>' : ''}`) +
    `<div class="grid g2"><div class="card"><h2>轮次</h2>${(approvals.items || []).length ? `<div class="notice warn" style="margin-bottom:10px"><b>待审批工具调用</b>${(approvals.items || []).map(a => `<div class="listrow"><div><b>${esc(a.kind)}</b><span>${esc(String((a.payload || {}).code || (a.payload || {}).url || '').slice(0, 90))}</span></div><div class="actions"><button class="btn small primary" data-approve="${esc(a.id)}">批准</button><button class="btn small danger" data-reject="${esc(a.id)}">拒绝</button></div></div>`).join('')}</div>` : ''}${ts.length ? ts.map(t => `<div class="listrow"><div><b>第 ${t.seq} 轮 · ${esc(t.input)}</b><span>${t.error ? esc(t.error) : (t.assistant_message || '')}</span></div><div class="actions">${statusBadge(t.state)} <button class="btn small" data-evidence="${t.id}">证据</button>${['QUEUED','RUNNING','RECOVERING'].includes(t.state)?`<button class="btn small danger" data-cancel="${t.id}">取消</button>`:''}${['FAILED','CANCELLED'].includes(t.state) && t.checkpoint_safe && !ts.some(x=>['QUEUED','RUNNING','RECOVERING'].includes(x.state))?`<button class="btn small" data-resume="${t.id}">从安全点续跑</button>`:''}</div></div>`).join('') : empty('还没有轮次。')}
      <div class="row" style="margin-top:12px"><input class="input" id="turn-input" placeholder="输入下一轮内容" style="flex:1"><button class="btn primary" id="send-turn">发送</button></div></div>
      <div class="card"><h2>工作文件 / 产物</h2>${fs.length ? `<table class="table"><thead><tr><th>文件</th><th>版本</th><th></th></tr></thead><tbody>${fs.map(f => `<tr><td><b>${esc(f.name)}</b>${f.artifact?' <span class="tag">产物</span>':''}</td><td>v${f.version}</td><td><div class="actions"><button class="btn small" data-preview="${esc(f.name)}">预览</button><button class="btn small" data-download="${esc(f.name)}">下载</button><button class="btn small" data-history="${esc(f.name)}">历史</button></div></td></tr>`).join('')}</tbody></table>` : empty('暂无文件。')}
        <div class="row" style="margin-top:12px"><input class="input" id="file-name" placeholder="文件名" style="max-width:160px"><input type="file" id="file-input"><button class="btn" id="upload">上传</button></div><pre id="file-preview" class="hidden" style="max-height:260px;overflow:auto;background:#f8fafc;padding:10px;border-radius:8px"></pre></div></div>`;
  $('#back-sessions').onclick = () => nav('sessions');
  $('#send-turn').disabled = session.state !== 'ACTIVE';
  if ($('#close-session')) $('#close-session').onclick = () => {
    modal('关闭会话', '<p>关闭后不能继续发送消息，历史记录和文件保留。有活动轮次时请先取消或等待完成。</p><div id="close-error" class="notice warn hidden" role="alert"></div>', '<button class="btn danger" id="confirm-close">确认关闭会话</button>');
    $('#confirm-close').onclick = async () => {
      const b = $('#confirm-close'); b.disabled = true;
      try { await post(`/api/sessions/${id}/close`, {}); closeModal(); await renderSession(id); }
      catch(e) { if ($('#close-error')) { $('#close-error').textContent = e.message; $('#close-error').classList.remove('hidden'); } }
      finally { b.disabled = false; }
    };
  }

  if (ts.some(t => ['QUEUED','RUNNING','RECOVERING'].includes(t.state))) {
    sessionPoll = setTimeout(async () => {
      const cur = activeRoute();
      if (cur.route !== 'sessions' || cur.param !== id) return;
      const input = $('#turn-input')?.value || '';
      const scroll = window.scrollY;
      await route(false, true);
      if ($('#turn-input') && input) $('#turn-input').value = input;
      window.scrollTo(0, scroll);
    }, 3000);
  }
  $('#send-turn').onclick = async () => {
    const text = $('#turn-input').value.trim();
    if (!text) return;
    try { await post(`/api/sessions/${id}/turns`, {input: text}); toast('已提交'); nav('sessions', id); }
    catch (e) { toast(e.message); }
  };
  $$('[data-cancel]').forEach(b => b.onclick = async () => { try { await post(`/api/turns/${b.dataset.cancel}/cancel`, {}); toast('已取消'); nav('sessions', id); } catch (e) { toast(e.message); } });
  $$('[data-resume]').forEach(b => b.onclick = async () => { try { await post(`/api/turns/${b.dataset.resume}/resume`, {}); toast('已从安全点续跑'); nav('sessions', id); } catch (e) { toast(e.message); } });
  const decideApproval = action => async b => { try { await post(`/api/approvals/${b.dataset[action]}/decide`, {action}); toast(action === 'approve' ? '已批准' : '已拒绝'); nav('sessions', id); } catch (e) { toast(e.message); } };
  $$('[data-approve]').forEach(b => b.onclick = decideApproval('approve'));
  $$('[data-reject]').forEach(b => b.onclick = decideApproval('reject'));
  $$('[data-evidence]').forEach(b => b.onclick = async () => {
    try {
      const t = await get('/api/turns/' + b.dataset.evidence);
      const e = t.execution || {};
      const r = t.result && typeof t.result === 'object' ? t.result : {};
      let summary = '';
      if (r.summary) summary += Object.entries(r.summary).map(([k,v]) => `<dt>${esc(k)}</dt><dd>${esc(String(v))}</dd>`).join('');
      if (r.runtime) summary += `<dt>运行时</dt><dd>${esc(String(r.runtime))}</dd>`;
      if (Array.isArray(r.tool_events)) summary += `<dt>工具事件</dt><dd>${r.tool_events.map(x => `${esc(x.name)}: ${esc(x.status)}`).join(' · ')}</dd>`;
      if (r.stats) summary += `<dt>数据统计</dt><dd>${esc(JSON.stringify(r.stats))}</dd>`;
      const raw = Object.keys(r).length ? `<details style="margin-top:10px"><summary>原始结果</summary><pre class="codebox">${esc(JSON.stringify(r, null, 2))}</pre></details>` : '';
      const trace = await get(`/api/turns/${t.id}/steps`).catch(() => null);
      let timeline = '';
      if (trace?.steps?.length) {
        const toolsByStep = new Map();
        for (const tool of trace.tools) {
          if (!toolsByStep.has(tool.step)) toolsByStep.set(tool.step, []);
          toolsByStep.get(tool.step).push(tool);
        }
        timeline = `<h3>步骤时间线</h3><div class="list">${trace.steps.map(step => {
          const toolNotes = (toolsByStep.get(step.step) || []).map(tool =>
            `${esc(tool.tool)} · ${esc(tool.status)} · ${tool.duration_ms ?? 0} ms`).join('<br>');
          return `<div class="listrow"><div><b>第 ${step.step} 步 · ${esc(step.model || '模型')}</b>
            <span>${step.input_tokens} / ${step.output_tokens} token · ${esc(step.finish_reason || '—')}</span>
            ${toolNotes ? `<span>${toolNotes}</span>` : ''}</div></div>`;
        }).join('')}</div>`;
      } else if (!trace) {
        timeline = '<p class="small muted">暂时无法读取步骤时间线。</p>';
      }
      modal('执行证据 · 第 ' + t.seq + ' 轮', `<dl class="kv"><dt>状态</dt><dd>${statusBadge(t.state)}</dd><dt>执行</dt><dd>${esc(e.id || '-')}</dd><dt>Job</dt><dd>${esc(e.job_id || '-')}</dd><dt>版本</dt><dd>${esc(e.version_id || '-')}</dd><dt>实例</dt><dd>${esc(e.runtime_kind || '-')}</dd><dt>模型调用</dt><dd>${e.model_calls ?? 0}</dd><dt>输入/输出 token</dt><dd>${e.input_tokens ?? 0} / ${e.output_tokens ?? 0}</dd>${summary}</dl>${timeline}${raw}`);
    } catch (e) { toast(e.message); }
  });
  $$('[data-preview]').forEach(b => b.onclick = async () => {
    try { const r = await fetch(`/api/sessions/${id}/files/${encodeURIComponent(b.dataset.preview)}`, {headers:{Authorization:'Bearer '+TOKEN}}); $('#file-preview').textContent = (await r.text()).slice(0, 20000); $('#file-preview').classList.remove('hidden'); } catch (e) { toast(e.message); }
  });
  $$('[data-download]').forEach(b => b.onclick = async () => {
    const r = await fetch(`/api/sessions/${id}/files/${encodeURIComponent(b.dataset.download)}`, {headers:{Authorization:'Bearer '+TOKEN}});
    const blob = await r.blob(); const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = b.dataset.download; a.click();
  });
  $$('[data-history]').forEach(b => b.onclick = async () => {
    try {
      const h = await get(`/api/sessions/${id}/files/${encodeURIComponent(b.dataset.history)}/versions`);
      const rows = (h.items || []).map(v => `<tr><td>v${v.version}</td><td>${v.bytes} bytes</td><td>${new Date(v.created_at).toLocaleString()}</td><td><button class="btn small" data-version="${v.version}" data-name="${esc(b.dataset.history)}">下载</button></td></tr>`).join('');
      modal('文件历史 · ' + b.dataset.history, `<table class="table"><thead><tr><th>版本</th><th>大小</th><th>时间</th><th></th></tr></thead><tbody>${rows}</tbody></table>`);
      $$('[data-version]').forEach(x => x.onclick = async () => {
        const r = await fetch(`/api/sessions/${id}/files/${encodeURIComponent(x.dataset.name)}/versions/${x.dataset.version}`, {headers:{Authorization:'Bearer '+TOKEN}});
        const blob = await r.blob(); const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = x.dataset.name + '.v' + x.dataset.version; a.click();
      });
    } catch (e) { toast(e.message); }
  });
  $('#upload').onclick = async () => {
    const file = $('#file-input').files[0]; if (!file) return toast('选择文件');
    const raw = await file.arrayBuffer(); let bin=''; const bytes=new Uint8Array(raw); for (let i=0;i<bytes.length;i++) bin += String.fromCharCode(bytes[i]);
    try { await post(`/api/sessions/${id}/files`, {name: $('#file-name').value || file.name, content_b64: btoa(bin)}); toast('已上传'); nav('sessions', id); } catch (e) { toast(e.message); }
  };
}

async function renderApps() {
  setCrumb('客户接入');
  const apps = (await get('/api/applications')).items || [];
  view.innerHTML = pageHead('客户应用', '客户应用通过服务端凭据绑定智能体服务；浏览器和前端代码包不接触长期应用密钥。', '') +
    `<div class="card" style="margin-bottom:16px"><h2>新建客户应用</h2><div class="row"><input class="input" id="app-name" placeholder="应用名称" style="max-width:280px"><button class="btn primary" id="create-app">创建</button></div></div>
     <div class="card">${apps.length ? `<table class="table"><thead><tr><th>名称</th><th>状态</th><th>操作</th></tr></thead><tbody>${apps.map(a => `<tr><td><b>${esc(a.name)}</b></td><td>${statusBadge(a.state || 'ACTIVE')}</td><td><div class="actions"><button class="btn small" data-app="${a.id}">打开</button>${lifecycleActions('applications', a)}</div></td></tr>`).join('')}</tbody></table>` : empty('还没有客户应用。创建应用后绑定服务并签发服务端凭据。')}</div>`;
  $('#create-app').onclick = async () => { const name=$('#app-name').value.trim(); if(!name)return toast('请输入名称'); try{const a=await post('/api/applications',{name});nav('apps',a.id)}catch(e){toast(e.message)} };
  $$('[data-app]').forEach(b => b.onclick=()=>nav('apps',b.dataset.app));
  bindLifecycle(() => renderApps());
}

async function renderApp(id) {
  setCrumb('客户接入');
  const [app, creds, bindings, sessions, deployments] = await Promise.all([
    get('/api/applications/' + id), get(`/api/applications/${id}/credentials`),
    get(`/api/applications/${id}/deployments`), get(`/api/applications/${id}/sessions`), get('/api/deployments')
  ]);
  const cs = creds.items || [], bs = bindings.items || [], ss = sessions.items || [];
  const ds = (deployments.items || []).filter(d => d.state === 'ACTIVE');
  const endUsers = [...new Set(ss.map(s => s.end_user_id).filter(Boolean))];
  const primaryBinding = bs[0];
  view.innerHTML = pageHead(app.name, '客户应用通过服务端凭据绑定智能体服务；凭据只显示一次，浏览器不保存。',
    `<button class="btn" id="back-apps">返回列表</button><button class="btn" id="app-experience">体验配置</button>${lifecycleActions('applications', app)}<button class="btn primary" id="issue">签发凭据</button>`) +
    `<div class="grid g2"><div class="grid" style="gap:16px"><div class="card"><h2>接入概览</h2><div class="notice warn">应用凭据只显示一次。复制后放入客户后端环境变量；不要写入浏览器、前端代码包、localStorage/sessionStorage 或持久缓存。</div><pre class="codebox" style="margin-top:12px">AGENTONE_BASE_URL=${location.origin}
AGENTONE_APP_ID=${esc(app.id)}
AGENTONE_DEPLOYMENT_ID=${esc(primaryBinding ? primaryBinding.id : '<先绑定服务>')}
AGENTONE_APP_TOKEN=••••••••••  # 仅服务端，签发时显示一次</pre><div class="small muted" style="margin-top:6px">应用 ID 与绑定服务 ID 已自动填充；令牌只在签发弹窗显示一次。</div></div>
      <div class="card"><h2>服务绑定</h2>${bs.length ? `<table class="table"><thead><tr><th>服务</th><th>版本</th><th></th></tr></thead><tbody>${bs.map(d => `<tr><td><b>${esc(d.name)}</b></td><td>v${esc((d.active_version_id||'').slice(0,6))}</td><td><button class="btn small danger" data-unbind="${d.id}">解绑</button></td></tr>`).join('')}</tbody></table>` : empty('尚未绑定服务。')}
        <div class="row" style="margin-top:12px"><select class="select" id="bind-service" style="max-width:320px">${ds.map(d => `<option value="${d.id}">${esc(d.name)}</option>`).join('')}</select><button class="btn" id="bind">绑定服务</button></div></div></div>
      <div class="grid" style="gap:16px"><div class="card"><h2>凭据</h2>${cs.length ? `<table class="table"><thead><tr><th>标签</th><th>状态</th><th></th></tr></thead><tbody>${cs.map(c => `<tr><td>${esc(c.label || '-')}</td><td>${statusBadge(c.state)}</td><td><button class="btn small danger" data-revoke="${c.id}">撤销</button></td></tr>`).join('')}</tbody></table>` : empty('还没有凭据。')}</div>
        <div class="card"><h2>最终用户</h2>${endUsers.length ? `<div class="list">${endUsers.map(u => `<div class="listrow"><div><b>${esc(u)}</b><span>${ss.filter(s=>s.end_user_id===u).length} 个会话</span></div><span class="badge ok">隔离范围</span></div>`).join('')}</div>` : '<div class="small muted">还没有最终用户会话。最终用户必须由客户后端断言。</div>'}</div>
        <div class="card"><h2>会话</h2>${ss.length ? `<table class="table"><thead><tr><th>会话</th><th>用户</th><th>状态</th><th></th></tr></thead><tbody>${ss.slice(0,8).map(s => `<tr><td>${esc(s.title || s.id.slice(0,8))}</td><td>${esc(s.end_user_id || '-')}</td><td>${statusBadge(s.state)}</td><td><button class="btn small" data-session="${s.id}">打开</button></td></tr>`).join('')}</tbody></table>` : '<div class="small muted">暂无会话。</div>'}</div></div></div>`;
  bindLifecycle((kind, resource, action) => action === 'delete' ? nav('apps') : renderApp(id));
  $('#issue').disabled = app.state !== 'ACTIVE';
  $('#bind').disabled = app.state !== 'ACTIVE';
  $('#app-experience').onclick = () => nav('app-experience', id);
  $('#back-apps').onclick = () => nav('apps');
  $('#issue').onclick = async () => {
    try {
      const c = await post(`/api/applications/${id}/credentials`, {label: 'console'});
      modal('应用凭据（只显示一次）', `<div class="notice warn">复制到客户后端环境变量。关闭后不再显示；不要写入浏览器或前端代码包。</div><pre class="codebox" style="margin-top:10px">${esc(c.token)}</pre>`, '<button class="btn primary" id="copy-token">复制到剪贴板</button>');
      $('#copy-token').onclick = () => { navigator.clipboard.writeText(c.token); toast('已复制；请放入客户后端'); };
      nav('apps', id);
    } catch (e) { toast(e.message); }
  };
  $('#bind').onclick = async () => { const dep=$('#bind-service').value; if(!dep)return; try{await post(`/api/applications/${id}/deployments`,{deployment_id:dep});toast('已绑定');nav('apps',id)}catch(e){toast(e.message)} };
  $$('[data-unbind]').forEach(b => b.onclick = async () => { try{await del(`/api/applications/${id}/deployments/${b.dataset.unbind}`);toast('已解绑');nav('apps',id)}catch(e){toast(e.message)} });
  $$('[data-revoke]').forEach(b => b.onclick = async () => { try{await del(`/api/applications/${id}/credentials/${b.dataset.revoke}`);toast('已撤销');nav('apps',id)}catch(e){toast(e.message)} });
  $$('[data-session]').forEach(b => b.onclick = () => nav('sessions', b.dataset.session));
}

async function renderAppExperience(id) {
  const url = `/api/applications/${id}/ui`;
  const [app, profile] = await Promise.all([get('/api/applications/' + id), get(url)]);
  setCrumb('应用体验');
  view.innerHTML = pageHead(`${app.name} · 应用体验`, '配置应用标题、欢迎语及允许的宿主站点。',
    '<button class="btn" id="app-back">返回客户接入</button>') +
    `<form class="card" id="experience-form">
      <div class="field"><label for="experience-title">标题</label><input class="input" id="experience-title" maxlength="120" value="${esc(profile.title || '')}"></div>
      <div class="field"><label for="experience-welcome">欢迎语</label><textarea class="textarea" id="experience-welcome" maxlength="500">${esc(profile.welcome || '')}</textarea></div>
      <div class="field"><label for="experience-origins">允许来源（每行一个）</label><textarea class="textarea" id="experience-origins" placeholder="https://app.example.com">${esc((profile.allowed_origins || []).join('\n'))}</textarea></div>
      <label class="chip"><input type="checkbox" id="experience-files" ${profile.features?.files ? 'checked' : ''}>允许最终用户下载会话产物</label>
      <label class="chip"><input type="checkbox" id="experience-citations" ${profile.features?.citations ? 'checked' : ''}>显示已检索的知识来源</label>
      <label class="chip"><input type="checkbox" id="experience-uploads" ${profile.features?.uploads ? 'checked' : ''}>允许最终用户上传文件</label>
      <label class="chip"><input type="checkbox" id="experience-streaming" ${profile.features?.streaming ? 'checked' : ''}>实时流式回复</label>
      <button class="btn primary" type="submit" ${app.state === 'ACTIVE' ? '' : 'disabled'}>保存体验配置</button>
    </form>`;
  $('#app-back').onclick = () => nav('apps', id);
  $('#experience-form').onsubmit = async event => {
    event.preventDefault();
    const button = event.currentTarget.querySelector('button[type="submit"]');
    button.disabled = true;
    try {
      await api(url, {method: 'PUT', body: JSON.stringify({
        title: $('#experience-title').value, welcome: $('#experience-welcome').value,
        allowed_origins: $('#experience-origins').value.split('\n').map(item => item.trim()).filter(Boolean),
        theme: profile.theme, features: {...profile.features, files: $('#experience-files').checked,
          citations: $('#experience-citations').checked,
          streaming: $('#experience-streaming').checked,
          uploads: $('#experience-uploads').checked}
      })});
      toast('体验配置已保存');
    } catch (e) { toast(e.message); }
    finally { button.disabled = false; }
  };
}

async function renderCapabilities() {
  setCrumb('知识与工具');
  const [skills, knowledge, mcp, models] = await Promise.all([
    get('/api/skills'), get('/api/knowledge'), get('/api/mcp/service').catch(() => ({})),
    get('/api/model-connections')
  ]);
  const ingest = {};
  await Promise.all((knowledge.items || []).map(async k => {
    try {
      const rows = (await get(`/api/knowledge/${k.id}/ingestions`)).items || [];
      ingest[k.id] = rows[0] || null;
    } catch (e) { ingest[k.id] = null; }
  }));
  view.innerHTML = pageHead('知识与工具', '管理知识文档、Skills 和固定工具。', '') +
    `<div class="grid g2"><div class="card"><h2>Skills</h2><div class="row"><input class="input" id="skill-name" placeholder="名称" style="max-width:180px"><button class="btn primary" id="create-skill">创建并发布 v1</button></div><textarea class="textarea" id="skill-content" placeholder="技能指令文本" style="margin-top:10px"></textarea>${(skills.items||[]).length ? `<table class="table" style="margin-top:10px"><thead><tr><th>名称</th><th>状态</th><th>修订</th><th>操作</th></tr></thead><tbody>${(skills.items||[]).map(s=>`<tr><td>${esc(s.name)}</td><td>${statusBadge(s.state)}</td><td>r${s.revision}</td><td><div class="actions">${s.state === 'ACTIVE' ? `<button class="btn small" data-skill-publish="${s.id}">发布</button>` : ''}${lifecycleActions('skills', s)}</div></td></tr>`).join('')}</tbody></table>` : '<div class="small muted" style="margin-top:10px">暂无 Skill。</div>'}</div>
      <div class="card"><h2>Knowledge</h2><div class="row"><input class="input" id="kn-title" placeholder="标题" style="max-width:180px"><button class="btn primary" id="create-kn">创建并发布 v1</button></div><div class="field"><label for="kn-model">向量模型</label><select class="select" id="kn-model">
        <option value="">平台默认 BGE</option>${(models.items || []).filter(model => model.model_kind === 'embedding' && model.state === 'ACTIVE').map(model =>
          `<option value="${esc(model.id)}">${esc(model.name)}</option>`).join('')}
        </select></div><textarea class="textarea" id="kn-content" placeholder="文档内容" style="margin-top:10px"></textarea>${(knowledge.items||[]).length ? `<table class="table" style="margin-top:10px"><thead><tr><th>标题</th><th>状态</th><th>处理</th><th>可见性</th><th>操作</th></tr></thead><tbody>${(knowledge.items||[]).map(k=>`<tr><td>${esc(k.title)}</td><td>${statusBadge(k.state)}</td><td>${ingest[k.id] ? statusBadge(ingest[k.id].state) + (ingest[k.id].chunk_count ? ` <span class="small muted">· ${ingest[k.id].chunk_count} 块</span>` : '') : '<span class="small muted">-</span>'}${ingest[k.id]?.truncated ? `<div class="small muted">文档已截断${Number.isInteger(ingest[k.id].omitted_chunks) ? '，省略 ' + ingest[k.id].omitted_chunks + ' 个分块' : ''}，检索仅覆盖已处理内容。</div>` : ''}${ingest[k.id] && ingest[k.id].state === 'FAILED' ? `<div class="small muted">${esc(String(ingest[k.id].error || '').slice(0, 60))}</div>` : ''}</td><td>${k.application_id?'应用':'owner'}</td><td><div class="actions">${ingest[k.id] && ingest[k.id].state === 'FAILED' ? `<button class="btn small" data-kn-retry="${k.id}">重试处理</button>` : ''}${lifecycleActions('knowledge', k)}</div></td></tr>`).join('')}</tbody></table>` : '<div class="small muted" style="margin-top:10px">暂无文档。</div>'}</div>
      <div class="card"><h2>固定 MCP</h2><table class="table"><thead><tr><th>服务</th><th>工具</th><th>状态</th></tr></thead><tbody><tr><td>${esc(mcp.name||mcp.id||'-')}</td><td>${(mcp.tools||[]).map(t=>`<span class="tag">${esc(t)}</span>`).join(' ')}</td><td>${statusBadge(mcp.state||'ACTIVE')}</td></tr></tbody></table><div class="small muted" style="margin-top:8px">固定只读目录；不提供任意 MCP 地址或通用工具市场。</div></div></div>`;
  $('#create-skill').onclick = async () => { try{await post('/api/skills',{name:$('#skill-name').value,content:$('#skill-content').value});toast('已创建');nav('capabilities')}catch(e){toast(e.message)} };
  $$('[data-skill-publish]').forEach(b=>b.onclick=async()=>{try{const v=await post(`/api/skills/${b.dataset.skillPublish}/publish`,{});toast('已发布版本');nav('capabilities')}catch(e){toast(e.message)}});
  $('#create-kn').onclick = async () => { try{await post('/api/knowledge',{title:$('#kn-title').value,content:$('#kn-content').value,embedding_connection_id:$('#kn-model').value || null});toast('已创建');nav('capabilities')}catch(e){toast(e.message)} };
  $$('[data-kn-retry]').forEach(b=>b.onclick=async()=>{try{await post(`/api/knowledge/${b.dataset.knRetry}/reingest`,{});toast('已重新排队');nav('capabilities')}catch(e){toast(e.message)}});
  bindLifecycle(() => renderCapabilities());
}

async function renderModels() {
  setCrumb('模型网关');
  const models = await get('/api/model-connections');
  view.innerHTML = pageHead('模型网关', '注册、测试和管理对话与 Embedding 连接。', '') +
    `<div class="card" style="grid-column:1/-1"><h2>模型连接</h2><div class="formgrid"><div class="field"><label>名称</label><input class="input" id="mc-name" placeholder="我的模型"></div><div class="field"><label for="mc-kind">类型</label><select class="select" id="mc-kind"><option value="chat">对话</option><option value="embedding">Embedding</option></select></div><div class="field hidden" id="mc-dimensions-field"><label for="mc-dimensions">向量维度</label><input id="mc-dimensions" class="input" type="number" min="1" max="8192" value="1024"></div><div class="field"><label>协议</label><select class="select" id="mc-provider"><option value="anthropic">Anthropic 兼容</option><option value="openai">OpenAI 兼容</option><option value="ollama" disabled>Ollama</option></select></div><div class="field"><label>Base URL</label><input class="input" id="mc-base" placeholder="https://api.example.com"></div><div class="field"><label>模型名</label><input class="input" id="mc-model" placeholder="claude-sonnet-4-6"></div><div class="field"><label>API Key</label><input class="input" id="mc-key" type="password" autocomplete="off" placeholder="内网 vLLM 可留空"></div><div class="field"><label>&nbsp;</label><button class="btn primary" id="mc-create">创建连接</button></div></div>${(models.items||[]).length ? `<table class="table" style="margin-top:12px"><thead><tr><th>名称</th><th>协议/模型</th><th>Base URL</th><th>状态</th><th>操作</th></tr></thead><tbody>${(models.items||[]).map(m=>`<tr><td>${esc(m.name)}</td><td>${esc(m.provider)} / ${esc(m.model)}${m.model_kind === 'embedding' ? ' · Embedding (' + esc(m.embedding_dimensions) + ')' : ''}</td><td class="mono">${esc(m.base_url)}</td><td>${statusBadge(m.state)}${m.last_test_error?`<div class="small muted">${esc(m.last_test_error)}</div>`:''}</td><td><div class="actions"><button class="btn small" data-mc-test="${esc(m.id)}">测试</button><button class="btn small" data-mc-key="${esc(m.id)}">更新 Key</button><button class="btn small danger" data-mc-del="${esc(m.id)}">删除</button></div></td></tr>`).join('')}</tbody></table>` : '<div class="small muted" style="margin-top:10px">暂无模型连接。</div>'}</div>`;
  $('#mc-kind').onchange = () => {
    const embedding = $('#mc-kind').value === 'embedding';
    const provider = $('#mc-provider');
    provider.querySelector('[value="ollama"]').disabled = !embedding;
    provider.querySelector('[value="anthropic"]').disabled = embedding;
    if (provider.selectedOptions[0]?.disabled) provider.value = embedding ? 'ollama' : 'openai';
    $('#mc-dimensions-field').classList.toggle('hidden', !embedding);
  };
  $('#mc-create').onclick = async () => {
    const button = $('#mc-create');
    button.disabled = true;
    try {
      await post('/api/model-connections', {
        name: $('#mc-name').value, provider: $('#mc-provider').value,
        base_url: $('#mc-base').value, model: $('#mc-model').value,
        api_key: $('#mc-key').value, model_kind: $('#mc-kind').value,
        embedding_dimensions: $('#mc-kind').value === 'embedding' ? Number($('#mc-dimensions').value) : null
      });
      $('#mc-key').value = '';
      toast('已创建');
      await renderModels();
    } catch (e) { toast(e.message); }
    finally { button.disabled = false; }
  };
  $$('[data-mc-test]').forEach(button => button.onclick = async () => {
    button.disabled = true;
    try {
      const result = await post(`/api/model-connections/${button.dataset.mcTest}/test`, {});
      toast(`连接正常 ${result.latency_ms}ms`);
    } catch (e) { toast(e.message); }
    finally { button.disabled = false; }
  });
  $$('[data-mc-key]').forEach(button => button.onclick = () => {
    modal('更新模型凭据',
      '<div class="field"><label for="new-model-key">新 API Key</label>' +
      '<input class="input" id="new-model-key" type="password" autocomplete="off"></div>',
      '<button class="btn primary" id="save-model-key">保存</button>');
    $('#save-model-key').onclick = async () => {
      const field = $('#new-model-key');
      if (!field.value) return toast('请输入新 Key');
      const save = $('#save-model-key');
      save.disabled = true;
      try {
        await api(`/api/model-connections/${button.dataset.mcKey}`, {
          method: 'PUT', body: JSON.stringify({api_key: field.value})
        });
        field.value = '';
        closeModal();
        toast('凭据已更新');
      } catch (e) { toast(e.message); }
      finally { save.disabled = false; }
    };
  });
  $$('[data-mc-del]').forEach(button => button.onclick = async () => {
    if (!confirm('确认删除模型连接？有服务、未关闭会话或 Memory 实例使用时会拒绝删除。')) return;
    button.disabled = true;
    try {
      await del(`/api/model-connections/${button.dataset.mcDel}`);
      toast('已删除');
      await renderModels();
    } catch (e) { toast(e.message); }
    finally { button.disabled = false; }
  });
}

async function renderMemory() {
  setCrumb('记忆');
  const [models, instances] = await Promise.all([get('/api/model-connections'), get('/api/memory-instances')]);
  const memItems = (await get('/api/memory?limit=50').catch(() => ({items: []}))).items || [];
  const memFacts = (await get('/api/memory/facts?state=CANDIDATE&limit=50').catch(() => ({items: []}))).items || [];
  const changes = (await get('/api/memory/changes?state=PENDING&limit=50')).items || [];
  view.innerHTML = pageHead('记忆', '管理实例、显式记忆和抽取候选。', '') +
    `<div class="grid"><div class="card" style="grid-column:1/-1"><h2>Memory 实例</h2>
        <div class="formgrid"><div class="field"><label for="mi-name">名称</label><input class="input" id="mi-name"></div>
        <div class="field"><label for="mi-engine">引擎</label><select class="select" id="mi-engine"><option value="mem0">Mem0</option><option value="explicit">显式记忆</option></select></div>
        <div class="field"><label for="mi-model">抽取模型</label><select class="select" id="mi-model"><option value="">请选择</option>${(models.items || []).filter(m => m.state === 'ACTIVE' && m.model_kind !== 'embedding').map(m => `<option value="${esc(m.id)}">${esc(m.name)}</option>`).join('')}</select></div></div>
        <button class="btn primary" id="mi-create">创建实例</button>
        ${(instances.items || []).map(m => `<div class="listrow"><div><b>${esc(m.name)}</b><span>${esc(m.engine)}${m.model_connection_id ? ' · ' + esc((models.items || []).find(c => c.id === m.model_connection_id)?.name || '连接不可用') : (m.engine === 'mem0' ? ' · 抽取已暂停' : '')}</span></div>${m.engine === 'mem0' ? `<button class="btn small" data-mi-bind="${esc(m.id)}">换绑抽取模型</button>` : ''}</div>`).join('')}
      </div>
      <div class="card" style="grid-column:1/-1"><h2>Memory</h2><div class="row between"><b>显式记忆</b><span class="small muted">值默认隐藏；显示动作写入审计</span></div>${memItems.length ? `<table class="table" style="margin-top:8px"><thead><tr><th>智能体</th><th>作用域</th><th>键</th><th>修订</th><th>操作</th></tr></thead><tbody>${memItems.map(m=>`<tr><td>${esc(String(m.agent_id||'').slice(0,8))}</td><td>${esc(m.scope)}</td><td>${esc(m.key)}</td><td>r${m.revision}</td><td><div class="actions"><button class="btn small" data-mem-reveal="${esc(m.id)}">显示</button><button class="btn small danger" data-mem-delete="${esc(m.id)}" data-agent="${esc(m.agent_id)}" data-scope="${esc(m.scope)}" data-key="${esc(m.key)}" data-rev="${m.revision}">删除</button></div></td></tr>`).join('')}</tbody></table>` : '<div class="small muted" style="margin-top:8px">暂无显式记忆。</div>'}
        <div class="row between" style="margin-top:16px"><b>抽取候选</b><span class="small muted">默认不自动接受；接受后才参与检索</span></div>${memFacts.length ? `<table class="table" style="margin-top:8px"><thead><tr><th>摘要</th><th>置信度</th><th>操作</th></tr></thead><tbody>${memFacts.map(f=>`<tr><td>${f.supersedes ? '更新提案 · ' : '新增提案 · '}${esc(f.preview || '')}${f.supersedes ? `<div class="small muted">替代事实 ${esc(f.supersedes)}</div>` : ''}${f.near_duplicate_of ? `<div class="small muted">与事实 ${esc(String(f.near_duplicate_of).slice(0,8))} 近似（${Number(f.near_duplicate_score).toFixed(2)}），接受前请确认</div>` : ''}<div class="small muted">${esc((instances.items || []).find(m => m.id === f.memory_instance_id)?.name || '历史记忆')}</div></td><td>${f.confidence == null ? '-' : Number(f.confidence).toFixed(2)}</td><td><div class="actions"><button class="btn small" data-fact-reveal="${esc(f.id)}">显示</button><button class="btn small primary" data-fact-accept="${esc(f.id)}">接受</button><button class="btn small danger" data-fact-reject="${esc(f.id)}">拒绝</button></div></td></tr>`).join('')}</tbody></table>` : '<div class="small muted" style="margin-top:8px">暂无候选。</div>'}</div></div>`;
  const changePanel = document.createElement('section');
  changePanel.className = 'card';
  changePanel.innerHTML = '<h2>删除提案</h2>' + (changes.length ? changes.map(change =>
    `<div class="listrow"><div><b>${esc(change.action === 'delete' ? '删除事实' : change.action)}</b><span>${esc(change.current_text || change.fact_id)}</span></div>
    <div class="actions"><button class="btn small danger" data-change-accept="${esc(change.id)}">接受删除</button>
    <button class="btn small" data-change-reject="${esc(change.id)}">拒绝</button></div></div>`).join('') : '<p class="small muted">暂无删除提案。</p>');
  view.append(changePanel);
  const decideChange = async (button, action) => {
    button.disabled = true;
    try {
      const id = button.dataset.changeAccept || button.dataset.changeReject;
      await post(`/api/memory/changes/${id}/${action}`, {});
      await renderMemory();
    } catch (error) { toast(error.message); button.disabled = false; }
  };
  $$('[data-change-accept]').forEach(button => button.onclick = () => decideChange(button, 'accept'));
  $$('[data-change-reject]').forEach(button => button.onclick = () => decideChange(button, 'reject'));
  $('#mi-engine').onchange = () => { $('#mi-model').disabled = $('#mi-engine').value === 'explicit'; };
  $('#mi-create').onclick = async () => {
    const button = $('#mi-create');
    const engine = $('#mi-engine').value;
    button.disabled = true;
    try {
      await post('/api/memory-instances', {name: $('#mi-name').value, engine,
        model_connection_id: engine === 'mem0' ? $('#mi-model').value || null : null});
      toast('实例已创建');
      await renderMemory();
    } catch (e) { toast(e.message); }
    finally { button.disabled = false; }
  };
  $$('[data-mi-bind]').forEach(button => button.onclick = () => {
    const instance = (instances.items || []).find(item => item.id === button.dataset.miBind);
    if (!instance) return;
    const choices = (models.items || []).filter(item => item.state === 'ACTIVE' && item.model_kind !== 'embedding');
    const options = choices.map(item =>
      `<option value="${esc(item.id)}" ${item.id === instance.model_connection_id ? 'selected' : ''}>${esc(item.name)}</option>`
    ).join('');
    modal('更换抽取模型', `<label for="mi-new-model">抽取模型</label>
      <select class="select" id="mi-new-model"><option value="">解绑并暂停抽取</option>${options}</select>
      <p class="hint">已审核记忆和已有索引会保留。</p>`,
      '<button class="btn primary" id="mi-save-model">保存</button>');
    $('#mi-save-model').onclick = async () => {
      const save = $('#mi-save-model');
      save.disabled = true;
      try {
        await api(`/api/memory-instances/${instance.id}/model`, {method:'PUT',
          body:JSON.stringify({model_connection_id:$('#mi-new-model').value || null})});
        closeModal();
        toast('抽取模型已更新');
        await renderMemory();
      } catch (e) { toast(e.message); }
      finally { save.disabled = false; }
    };
  });
  $$('[data-mem-reveal]').forEach(b=>b.onclick=async()=>{try{const r=await post('/api/memory/reveal',{target:'item',id:b.dataset.memReveal});modal('记忆内容',`<pre class="codebox">${esc(r.value)}</pre>`)}catch(e){toast(e.message)}});
  $$('[data-fact-reveal]').forEach(b=>b.onclick=async()=>{try{const r=await post('/api/memory/reveal',{target:'fact',id:b.dataset.factReveal});modal('记忆事实',`<pre class="codebox">${esc(r.text)}</pre>`)}catch(e){toast(e.message)}});
  $$('[data-mem-delete]').forEach(b=>b.onclick=()=>{
    const {agent,scope,key,rev}=b.dataset;
    const itemId=b.dataset.memDelete;
    modal('删除记忆',`<p>删除 <b>${esc(key)}</b>（${esc(scope)}，修订 r${rev}）？删除后不能恢复。</p>`,`<button class="btn danger" id="mem-del-confirm">删除</button>`);
    $('#mem-del-confirm').onclick=async()=>{try{await api('/api/memory',{method:'DELETE',body:JSON.stringify({id:itemId,expected_revision:Number(rev)})});closeModal();toast('已删除');nav('memory')}catch(e){toast(e.message)}};
  });
  const decide=(id,action)=>async()=>{try{await post(`/api/memory/facts/${id}/${action}`,{});toast(action==='accept'?'已接受':'已拒绝');nav('memory')}catch(e){toast(e.message)}};
  $$('[data-fact-accept]').forEach(b=>b.onclick=decide(b.dataset.factAccept,'accept'));
  $$('[data-fact-reject]').forEach(b=>b.onclick=decide(b.dataset.factReject,'reject'));
}

async function renderUsage() {
  setCrumb('用量与审计');
  const [u, modelUsage] = await Promise.all([get('/api/usage'), get('/api/usage/models')]);
  const totals = u.totals || {};
  view.innerHTML = pageHead('用量与审计', '真实用量计数；未接入计费/账单，不展示金额。', '') +
    `<div class="stats">${Object.entries(totals).map(([k,v])=>`<div class="stat"><span>${esc(k)}</span><b>${v}</b><small>平台计数</small></div>`).join('') || `<div class="stat"><span>暂无用量</span><b>0</b><small>还没有执行记录</small></div>`}</div>
     <div class="card"><h2>模型用量 · 最近 ${modelUsage.window_days} 天</h2>
       ${modelUsage.items.length ? `<table class="table"><thead><tr><th>连接</th><th>用途</th><th>成功</th><th>失败</th><th>输入 / 输出 Token</th><th>平均耗时</th></tr></thead>
       <tbody>${modelUsage.items.map(item => `<tr><td>${esc(item.name || (item.connection_id ? '历史连接' : '平台默认模型'))}</td>
         <td>${item.source === 'memory' ? 'Memory 抽取' : '服务推理'}</td><td>${item.succeeded}</td><td>${item.failed}</td>
         <td>${item.input_tokens} / ${item.output_tokens}</td><td>${item.average_latency_ms} ms</td></tr>`).join('')}</tbody></table>` : empty('近 7 天尚无模型用量。')}
     </div>
     <div class="card"><h2>最近用量</h2>${(u.recent||[]).length ? `<table class="table"><thead><tr><th>类型</th><th>数量</th><th>时间</th></tr></thead><tbody>${u.recent.map(x=>`<tr><td>${esc(x.kind)}</td><td>${x.quantity} ${esc(x.unit)}</td><td>${new Date(x.created_at).toLocaleString()}</td></tr>`).join('')}</tbody></table>` : empty('暂无用量。')}</div>`;
}

async function renderAdmin() {
  setCrumb('管理控制台');
  if (!ME || ME.role !== 'admin') { view.innerHTML = pageHead('管理控制台','仅管理员可用。',''); view.innerHTML += `<div class="notice warn">当前账号不是管理员。</div>`; return; }
  const [users, audit] = await Promise.all([get('/api/admin/users'), get('/api/admin/audit')]);
  view.innerHTML = pageHead('管理控制台', '当前仅提供账户与审计；组织/IAM、计费、运行池、模型连接等公共云能力不在本批。', '<button class="btn primary" id="new-user">创建用户</button>') +
    `<div class="grid g2"><div class="card"><h2>账户</h2><table class="table"><thead><tr><th>用户名</th><th>角色</th></tr></thead><tbody>${(users.items||[]).map(u=>`<tr><td>${esc(u.username)}</td><td>${esc(u.role)}</td></tr>`).join('')}</tbody></table></div>
     <div class="card"><h2>审计</h2>${(audit.items||[]).length ? `<table class="table"><thead><tr><th>动作</th><th>资源</th><th>时间</th></tr></thead><tbody>${audit.items.slice(0,20).map(a=>`<tr><td>${esc(a.action)}</td><td>${esc(a.resource||'-')}</td><td>${new Date(a.created_at).toLocaleString()}</td></tr>`).join('')}</tbody></table>` : empty('暂无审计。')}</div></div>`;
  $('#new-user').onclick = async () => { const username=prompt('用户名'); if(!username)return; const role=(prompt('角色 user/admin','user')||'user'); try{const u=await post('/api/admin/users',{username,role});modal('用户已创建',`<div class="notice warn">令牌只显示一次，交给用户本人。</div><pre class="codebox">${esc(u.token)}</pre>`);nav('admin')}catch(e){toast(e.message)} };
}

function bindNav() {
  $$('[data-nav]').forEach(b => b.onclick = (e) => { e.preventDefault(); nav(b.dataset.nav, b.dataset.id || ''); });
}

$('#login-form').onsubmit = async (e) => {
  e.preventDefault();
  const token = $('#login-token').value.trim();
  if (!token) return;
  TOKEN = token; sessionStorage.setItem(TOKEN_KEY, token);
  try { await boot(); } catch (err) { $('#login-error').textContent = err.message; }
};
$('#logout').onclick = logout;
$$('.navitem').forEach(b => b.onclick = () => nav(b.dataset.route));
window.addEventListener('hashchange', () => { if (TOKEN) route(); });
if (TOKEN) boot();
if (!location.hash) history.replaceState(null, '', '#/overview');
