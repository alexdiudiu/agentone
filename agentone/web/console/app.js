const TOKEN_KEY = 'agentone_console_token';
const ACCOUNT_KEY = 'agentone_account_token';
const TENANT_KEY = 'agentone_active_tenant';
let TOKEN = sessionStorage.getItem(TOKEN_KEY) || '';
let ACCOUNT_TOKEN = sessionStorage.getItem(ACCOUNT_KEY) || '';
let ME = null;
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const esc = (v) => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const view = $('#view');
let sessionPoll = null;
let runtimeInstancePoll = null;
let knowledgePoll = null;
const turnOpenState = new Map();

function toast(msg) {
  const root = $('#toast-root');
  root.innerHTML = `<div class="toast">${esc(msg)}</div>`;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { root.innerHTML = ''; }, 3200);
}
let modalReturnFocus = null;
let modalOnClose = null;
function modal(title, body, actions = '') {
  closeModal();
  modalReturnFocus = document.activeElement;
  const root = $('#modal-root');
  root.innerHTML = `<div class="modal"><section class="modal-card" role="dialog" aria-modal="true" aria-labelledby="modal-title"><header class="modal-header"><h2 id="modal-title">${esc(title)}</h2><button class="btn ghost" data-modal-dismiss type="button" aria-label="关闭对话框">关闭</button></header><div id="modal-body">${body}</div><div class="modal-actions">${actions}<button class="btn" data-modal-close>取消</button></div></section></div>`;
  $$('[data-modal-close],[data-modal-dismiss]', root).forEach(b => b.onclick = closeModal);
  root.querySelector('.modal').onclick = e => { if (e.target.classList.contains('modal')) closeModal(); };
  root.onkeydown = e => {
    if (e.key === 'Escape') { e.preventDefault(); closeModal(); }
    if (e.key !== 'Tab') return;
    const controls = $$('button:not(:disabled),input:not(:disabled),select:not(:disabled),textarea:not(:disabled),a[href],[tabindex="0"]', root).filter(el => !el.closest('[hidden],.hidden') && el.getClientRects().length);
    if (!controls.length) return;
    const first = controls[0], last = controls.at(-1);
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  };
  queueMicrotask(() => ($('#modal-body input:not([type="hidden"]),#modal-body select,#modal-body textarea', root) || root.querySelector('[data-modal-close]'))?.focus());
  return root;
}
function closeModal() {
  if (modalOnClose) { const callback = modalOnClose; modalOnClose = null; callback(); }
  $('#modal-root').innerHTML = '';
  if (modalReturnFocus?.isConnected) modalReturnFocus.focus();
  modalReturnFocus = null;
}

// Turn existing, real API forms into focused creation flows without copying
// fields or handlers. Closing returns the same nodes to their hidden host.
function resourceCreateForm(field, title, buttonLabel, required = []) {
  const anchor = $(field);
  if (!anchor) return;
  const grid = anchor.closest('.formgrid');
  if (!grid || grid.dataset.resourceForm) return;
  grid.dataset.resourceForm = '1';
  const card = grid.closest('.card');
  const heading = card?.querySelector('h2');
  const host = document.createElement('div');
  host.className = 'hidden'; grid.before(host); host.append(grid);
  if (['#sk-name','#mcp-name'].includes(field)) {
    [...card.children].filter(el => el.matches('.field,.row')).forEach(el => { el.classList.add('form-full'); grid.append(el); });
  }
  if (field === '#mc-name') {
    const section = document.createElement('h3'); section.className='form-full form-section'; section.textContent='连接与凭据';
    $('#mc-provider', grid)?.closest('.field').before(section);
  }
  if (field === '#tool-name') { anchor.maxLength = 120; anchor.pattern = '[A-Za-z0-9][A-Za-z0-9_.-]{0,119}'; anchor.title = '字母或数字开头，可包含连字符、下划线和点，最多 120 个字符'; }
  if (field === '#mc-name' || field === '#mi-name') anchor.maxLength = 120;
  required.forEach(selector => { const input = $(selector, grid); if (input) input.required = true; });
  $$('input,select,textarea', grid).forEach(input => {
    const label = input.closest('.field')?.querySelector('label');
    if (label && input.id) label.htmlFor = input.id;
  });
  const externalIds = {'#mi-name':'#mi-create','#kb-name':'#kb-create','#sk-name':'#sk-create','#mcp-name':'#mcp-create','#img-name':'#img-create'};
  const externalButton = externalIds[field] ? $(externalIds[field]) : null;
  if (externalButton && !grid.contains(externalButton)) { const actionField = document.createElement('div'); actionField.className = 'field'; grid.append(actionField); actionField.append(externalButton); }
  const createButton = grid.querySelector('button');
  if (createButton) {
    createButton.classList.add('form-submit');
    createButton.closest('.field')?.classList.add('form-submit-field');
    createButton.addEventListener('click', e => {
      const invalid = $$('input,select,textarea', grid).find(input => !input.checkValidity());
      if (invalid) { e.preventDefault(); e.stopImmediatePropagation(); invalid.reportValidity(); }
    }, true);
  }
  grid.addEventListener('keydown', e => { if (e.key === 'Enter' && e.target.tagName === 'INPUT') { e.preventDefault(); createButton?.click(); } });
  if (heading && ['#tool-name','#tv-kind','#mcp-name','#sk-name','#kb-name','#img-name'].includes(field)) heading.classList.add('hidden');
  const open = document.createElement('button'); open.className = 'btn primary'; open.type = 'button';
  open.textContent = buttonLabel;
  open.onclick = () => {
    const intro = field === '#tool-name' ? '创建工具定义后可新增不可变版本。自定义工具目前仅登记定义，不会启动沙箱或获得执行权限。' : field === '#mc-name' ? '选择平台已批准的模型来源并填写模型信息。凭据加密保存，创建后可测试连通性并绑定到服务。' : '填写配置后创建。创建成功后可在列表管理和绑定资源。';
    modal(title, `<p class="form-intro">${intro}</p><div id="create-form-slot"></div>`);
    $('#create-form-slot').append(grid);
    const actionField = createButton?.closest('.field');
    if (createButton && actionField) { actionField.classList.add('hidden'); $('#modal-root .modal-actions').prepend(createButton); }
    modalOnClose = () => { if (createButton && actionField) { actionField.append(createButton); actionField.classList.remove('hidden'); } host.append(grid); };
  };
  view.querySelector('.pagehead .actions')?.prepend(open);
  // Empty creation-only cards are removed from layout; mixed cards retain lists.
  if (card && ['#tool-name','#tv-kind','#mcp-name','#sk-name','#kb-name','#img-name'].includes(field)) card.classList.add('creation-host');
}
function mcpBindingForSave(serverId, selectedTools, previousBindings, refresh = false) {
  const tools = [...new Set(selectedTools)].sort();
  const previous = previousBindings.find(item => item.server_id === serverId);
  const unchanged = previous && JSON.stringify([...(previous.tools || [])].sort()) === JSON.stringify(tools);
  if (!refresh && unchanged && previous.catalog_sha256 && previous.tool_version_ids?.length) {
    return {server_id:serverId,tools,catalog_sha256:previous.catalog_sha256,tool_version_ids:[...previous.tool_version_ids]};
  }
  return {server_id:serverId,tools};
}

function componentActions(kind, item) {
  if (item.scope === 'builtin' || item.source === 'mcp') return '';
  return `<button class="btn small" data-component-impact="${esc(item.id)}" data-kind="${kind}">使用方</button><button class="btn small" data-component-action="${item.state === 'ACTIVE' ? 'offline' : 'restore'}" data-kind="${kind}" data-id="${esc(item.id)}" data-name="${esc(item.name)}" data-state="${esc(item.state)}">${item.state === 'ACTIVE' ? '下线' : '恢复'}</button><button class="btn small danger" data-component-action="delete" data-kind="${kind}" data-id="${esc(item.id)}" data-name="${esc(item.name)}" data-state="${esc(item.state)}">删除</button>`;
}
function bindComponentActions(refresh) {
  const report = r => `<p class="form-intro">${esc(r.offline_behavior || '下线停止新绑定，已有使用方排空；不释放存储或记忆。')}</p><h3>使用方 · ${r.reference_count ?? (r.references || []).length}</h3>${(r.references || []).length ? `<div class="impact-list">${r.references.map(x => `<div><b>${esc(x.kind)}</b><span>${esc(x.name)}</span><code>${esc(x.id)}</code><span class="badge">${esc(x.state)} · ${x.blocks_delete===false?'仅历史引用':'阻止删除'}</span></div>`).join('')}</div>` : '<div class="empty compact">当前没有引用。</div>'}`;
  $$('[data-component-impact]').forEach(b => b.onclick = async () => {
    b.disabled = true;
    try { const r = await get(`/api/components/${b.dataset.kind}/${b.dataset.componentImpact}/impact`); modal('组件使用方', report(r)); }
    catch (e) { toast(e.message); } finally { b.disabled = false; }
  });
  $$('[data-component-action]').forEach(b => b.onclick = async () => {
    const {kind, id, name, state} = b.dataset, action = b.dataset.componentAction;
    const labels = {offline:'下线',restore:'恢复',delete:'删除'};
    b.disabled = true;
    try {
      const r = await get(`/api/components/${kind}/${id}/impact`);
      const blocked = action === 'delete' && (state === 'ACTIVE' || !r.can_delete);
      modal(`${labels[action]} ${name}`, `${report(r)}${blocked ? '<div class="notice warn">当前不能删除。请先下线；历史版本、会话或数据引用需保留，不会自动解除。</div>' : '<div class="notice">此操作会更新组件状态，不删除运行数据；已有引用将在提交时重新校验。</div>'}`, `<button class="btn ${action==='delete'?'danger':'primary'}" id="confirm-component" ${blocked?'disabled':''}>确认${labels[action]}</button>`);
      $('#confirm-component').onclick = async () => {
        const submit = $('#confirm-component'); submit.disabled = true;
        try { await post(`/api/components/${kind}/${id}/lifecycle`, {action,expected_state:state}); closeModal(); toast(`已${labels[action]}`); await refresh(); }
        catch (e) { toast(e.message); } finally { submit.disabled = false; }
      };
    } catch (e) { toast(e.message); } finally { b.disabled = false; }
  });
}

async function api(path, opts = {}, timeout = 15000) {
  const headers = {'Content-Type': 'application/json', ...(opts.headers || {})};
  if (TOKEN) headers.Authorization = 'Bearer ' + TOKEN;
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeout);
  let res, raw;
  try {
    res = await fetch(path, {...opts, headers, signal: ctrl.signal});
    raw = await res.text();
  }
  catch (e) {
    if (e.name === 'AbortError') throw new Error('请求超时（' + Math.round(timeout / 1000) + 's）：' + path);
    throw e;
  }
  finally { clearTimeout(timer); }
  let data = {};
  try { data = raw ? JSON.parse(raw) : {}; } catch (e) { data = {raw}; }
  if (res.status === 401) { logout(); throw new Error('登录已失效，请重新登录'); }
  if (!res.ok) {
    const message = data.error || `HTTP ${res.status}`;
    const dialog = $('#modal-body');
    if (dialog) { let error = dialog.querySelector('.form-error'); if (!error) { error = document.createElement('div'); error.className = 'notice warn form-error'; error.setAttribute('role', 'alert'); dialog.prepend(error); } error.textContent = message; }
    throw new Error(message);
  }
  return data;
}
const get = (path) => api(path);
const post = (path, body = {}, timeout = 15000) => api(path, {method: 'POST', body: JSON.stringify(body)}, timeout);
const del = (path) => api(path, {method: 'DELETE'});

// Account-level calls used before an active tenant exists (login/switch).
async function authCall(token, path, opts = {}, timeout = 15000) {
  const headers = {'Content-Type': 'application/json', ...(opts.headers || {})};
  if (token) headers.Authorization = 'Bearer ' + token;
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeout);
  let res, raw;
  try {
    res = await fetch(path, {...opts, headers, signal: ctrl.signal});
    raw = await res.text();
  }
  catch (e) {
    if (e.name === 'AbortError') throw new Error('请求超时：' + path);
    throw e;
  } finally { clearTimeout(timer); }
  let data = {};
  try { data = raw ? JSON.parse(raw) : {}; } catch (e) { data = {raw}; }
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

async function openTenant(accountToken, tenantId) {
  const session = await authCall(accountToken, '/api/tenant/session',
    {method: 'POST', body: JSON.stringify({tenant_id: tenantId})});
  TOKEN = session.token;
  sessionStorage.setItem(TOKEN_KEY, TOKEN);
  localStorage.setItem(TENANT_KEY, tenantId);
  return session;
}

async function switchTenant(tenantId) {
  try {
    const session = await openTenant(ACCOUNT_TOKEN || TOKEN, tenantId);
    await boot();
    toast('已切换到 ' + ((session.tenant && session.tenant.name) || tenantId));
  } catch (e) {
    toast(e.message);
    await boot();
  }
}

async function renewSession() {
  if (!ACCOUNT_TOKEN) return false;
  try {
    const saved = localStorage.getItem(TENANT_KEY);
    if (saved) {
      try { await openTenant(ACCOUNT_TOKEN, saved); return true; } catch (e) { /* fall through */ }
    }
    const account = await authCall(ACCOUNT_TOKEN, '/api/me');
    const pick = (account.tenants || []).find(t => t.id === account.tenant_id)
      || (account.tenants || [])[0];
    if (!pick) return false;
    await openTenant(ACCOUNT_TOKEN, pick.id);
    return true;
  } catch (e) { return false; }
}

function logout() {
  const account = ACCOUNT_TOKEN;
  TOKEN = ''; ACCOUNT_TOKEN = ''; ME = null;
  sessionStorage.removeItem(TOKEN_KEY); sessionStorage.removeItem(ACCOUNT_KEY);
  $('#app').classList.add('hidden'); $('#login').classList.remove('hidden');
  $('#login-password').value = '';
  $('#login-token').value = '';
  $('#login-error').textContent = '';
  if (account) fetch('/api/auth/logout', {method: 'POST', headers: {Authorization: 'Bearer ' + account}}).catch(() => {});
}
async function boot() {
  if (!TOKEN) return;
  try {
    try {
      ME = await authCall(TOKEN, '/api/me');
    } catch (e) {
      if (!(ACCOUNT_TOKEN && await renewSession())) throw e;
      ME = await authCall(TOKEN, '/api/me');
    }
    const platformAdmin = Boolean(ME.platform_admin || ME.role === 'admin');
    const tenantAdmin = Boolean(ME.tenant_admin)
      || (ME.tenants || []).some(t => t.role === 'admin');
    const tenant = ME.tenant || {};
    const tenantName = tenant.name || ME.tenant_id || '当前租户';
    $('#who').textContent = ME.username;
    $('#role').textContent = platformAdmin ? '平台管理员' : tenantAdmin ? '租户管理员' : '构建者 / 成员';
    $('#user-avatar').textContent = (ME.username || 'A').slice(0, 1).toUpperCase();
    $('#tenant-name').textContent = tenantName;
    $('#tenant-state').textContent = '活动租户 · ' + (tenant.state || 'ACTIVE');
    $('#tenant-crumb').textContent = tenantName;
    $('#tenant-badge').textContent = tenantName;
    const tenants = ME.tenants || [];
    const switcher = $('#tenant-switch');
    if (switcher) {
      if (tenants.length > 1) {
        switcher.innerHTML = tenants.map(t => `<option value="${esc(t.id)}">${esc(t.name)}${t.role === 'admin' ? '（管理员）' : ''}</option>`).join('');
        switcher.value = ME.tenant_id;
        switcher.style.display = '';
        switcher.onchange = () => switchTenant(switcher.value);
        $('#tenant-badge').style.display = 'none';
      } else {
        switcher.style.display = 'none';
        switcher.onchange = null;
        $('#tenant-badge').style.display = '';
      }
    }
    $('#admin-group').style.display = (platformAdmin || tenantAdmin) ? '' : 'none';
    $('#admin-nav').style.display = (platformAdmin || tenantAdmin) ? '' : 'none';
    const adminEntry = $('#admin-nav [data-route="admin"]');
    if (adminEntry) adminEntry.style.display = platformAdmin ? '' : 'none';
    $('#login').classList.add('hidden'); $('#app').classList.remove('hidden');
    const m = await get('/api/model-status').catch(() => ({}));
    $('#model-badge').textContent = m.configured ? '模型：' + m.model : '模型未配置';
    await route();
  } catch (e) { logout(); $('#login-error').textContent = e.message; }
}

function nav(name, param = '', query = {}) {
  const search = new URLSearchParams(query).toString();
  const target = '#/' + name + (param ? '/' + encodeURIComponent(param) : '') + (search ? '?' + search : '');
  if (location.hash === target) route();
  else location.hash = target;
}
function activeRoute() {
  const raw = (location.hash || '#/overview').replace(/^#\//, '');
  const [pathPart, query] = raw.split('?', 2);
  const bits = pathPart.split('/');
  return {route: bits[0] || 'overview', param: bits[1] ? decodeURIComponent(bits[1]) : '',
          tab: new URLSearchParams(query || '').get('tab') || '',
          service: new URLSearchParams(query || '').get('service') || ''};
}
function setCrumb(text) { $('#crumb').textContent = text; }
function setNav(route) {
  $$('.navitem').forEach(b => {
    const active = b.dataset.route === (route === 'app-experience' ? 'apps' : route);
    b.classList.toggle('active', active);
    if (active) b.setAttribute('aria-current', 'page');
    else b.removeAttribute('aria-current');
    b.setAttribute('aria-label', b.querySelector('.label')?.textContent || b.textContent.trim());
    b.title = b.getAttribute('aria-label');
  });
}

function attachTableTools(root = view) {
  root.querySelectorAll('table.table:not(.no-tools)').forEach(table => {
    if (table.dataset.toolsApplied) return;
    const tbody = table.querySelector('tbody');
    const rows = tbody ? Array.from(tbody.querySelectorAll('tr')) : [];
    if (!rows.length) return;
    table.dataset.toolsApplied = '1';
    const bar = document.createElement('div');
    bar.className = 'table-tools';
    const input = document.createElement('input');
    input.className = 'input';
    input.placeholder = '筛选当前列表…';
    input.setAttribute('aria-label', '筛选当前列表');
    const info = document.createElement('span');
    info.className = 'small muted';
    const prev = document.createElement('button');
    prev.className = 'btn small';
    prev.textContent = '上一页';
    const pageLabel = document.createElement('span');
    pageLabel.className = 'small';
    const next = document.createElement('button');
    next.className = 'btn small';
    next.textContent = '下一页';
    bar.append(input, info, prev, pageLabel, next);
    table.parentNode.insertBefore(bar, table);
    const pageSize = 15;
    let page = 1;
    let query = '';
    const apply = () => {
      const needle = query.toLowerCase();
      const filtered = rows.filter(row => !needle ||
        row.textContent.toLowerCase().includes(needle));
      const pages = Math.max(1, Math.ceil(filtered.length / pageSize));
      page = Math.min(page, pages);
      rows.forEach(row => { row.style.display = 'none'; });
      filtered.slice((page - 1) * pageSize, page * pageSize)
        .forEach(row => { row.style.display = ''; });
      info.textContent = `${filtered.length} 条`;
      pageLabel.textContent = `${page} / ${pages}`;
      prev.disabled = page <= 1;
      next.disabled = page >= pages;
    };
    input.oninput = () => { query = input.value; page = 1; apply(); };
    prev.onclick = () => { page -= 1; apply(); };
    next.onclick = () => { page += 1; apply(); };
    apply();
  });
}

let routeChain = Promise.resolve();
let routeSeq = 0;
function route(showLoading = true, soft = false) {
  // Serialize navigation, but skip a queued render that has already been
  // superseded by a newer navigation.
  const seq = ++routeSeq;
  routeChain = routeChain.then(() => {
    if (seq !== routeSeq) return;
    return routeNow(showLoading, soft);
  }).catch(() => {});
  return routeChain;
}

async function routeNow(showLoading = true, soft = false) {
  clearTimeout(sessionPoll);
  clearTimeout(knowledgePoll);
  knowledgePoll = null;
  clearInterval(runtimeInstancePoll);
  runtimeInstancePoll = null;
  if (!soft) closeModal();
  const {route: r, param} = activeRoute();
  setNav(r === 'sessions' ? 'session-stores' : r);
  const before = view.innerHTML;
  // Hold on to the live nodes so a failed navigation can restore the page
  // with its event handlers, not just a copy of the markup.
  const beforeNodes = Array.from(view.childNodes);
  let loadingTimer = null;
  if (showLoading) {
    loadingTimer = setTimeout(() => {
      view.innerHTML = '<div class="loading">加载中…</div>';
    }, 160);
  }
  try {
    if (r === 'overview') await renderOverview();
    else if (r === 'agents' && param) await renderAgent(param);
    else if (r === 'agents') await renderAgents();
    else if (r === 'services' && param === 'new') await renderCreateService();
    else if (r === 'services' && param) await renderService(param);
    else if (r === 'services') await renderServices();
    else if (r === 'sessions' && param) await renderSession(param);
    else if (r === 'sessions') await renderSessionStores();
    else if (r === 'session-stores' && param) await renderSessionStore(param);
    else if (r === 'session-stores') await renderSessionStores();
    else if (r === 'capabilities') await renderCapabilities();
    else if (r === 'images' && param) await renderImage(param);
    else if (r === 'images') await renderImages();
    else if (r === 'knowledge' && param) await renderKnowledgeBase(param);
    else if (r === 'knowledge') await renderKnowledge();
    else if (r === 'skills' && param) await renderSkill(param);
    else if (r === 'skills') await renderSkills();
    else if (r === 'tools' && param) await renderTool(param);
    else if (r === 'tools') await renderTools();
    else if (r === 'sandbox-services' && param) await renderSandboxService(param);
    else if (r === 'sandbox-services') await renderSandboxServices();
    else if (r === 'vpcs') await renderVpcs();
    else if (r === 'projects' && param) await renderProject(param);
    else if (r === 'mcp' && param) await renderMcpServer(param);
    else if (r === 'mcp') await renderMcp();
    else if (r === 'apidocs') await renderApiDocs();
    else if (r === 'models') await renderModels();
    else if (r === 'memory' && param) await renderMemoryInstance(param);
    else if (r === 'memory') await renderMemory();
    else if (r === 'app-experience' && param) await renderAppExperience(param);
    else if (r === 'apps' && param) await renderApp(param);
    else if (r === 'apps') await renderApps();
    else if (r === 'usage') await renderUsage();
    else if (r === 'tenant') await renderTenant(param);
    else if (r === 'policy') await renderPolicy();
    else if (r === 'admin') await renderAdmin();
    else await renderOverview();
    attachTableTools();
    enhanceResourceForms();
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
  } finally {
    if (loadingTimer) clearTimeout(loadingTimer);
  }
}

function pageHead(title, sub, actions = '') {
  return `<div class="pagehead"><div><h1>${esc(title)}</h1><p class="sub">${esc(sub)}</p></div><div class="actions">${actions}</div></div>`;
}
function detailTabs(groups) {
  const head = view.querySelector(':scope > .pagehead');
  const nodes = [...view.children].filter(el => el !== head);
  if (!head || !nodes.length) return;
  const bar = document.createElement('div');
  bar.className = 'tabs detail-tabs';
  bar.setAttribute('role', 'tablist');
  const panels = document.createElement('div');
  panels.className = 'detail-panels';
  const buttons = [];
  const show = (index, persist = false) => {
    buttons.forEach((button, i) => {
      button.classList.toggle('active', i === index);
      button.setAttribute('aria-selected', i === index ? 'true' : 'false');
      button.tabIndex = i === index ? 0 : -1;
    });
    [...panels.children].forEach((panel, i) => { panel.hidden = i !== index; });
    if (persist) {
      const url = new URL(location.href);
      const [path, query] = url.hash.split('?');
      const params = new URLSearchParams(query || '');
      params.set('tab', groups[index].label);
      url.hash = path + '?' + params.toString();
      history.replaceState(null, '', url);
    }
  };
  groups.forEach((group, index) => {
    const panel = document.createElement('section');
    panel.className = 'detail-panel';
    panel.setAttribute('role', 'tabpanel');
    panel.id = `detail-panel-${index}`;
    panel.setAttribute('aria-labelledby', `detail-tab-${index}`);
    (group.indexes || []).forEach(i => { if (nodes[i]) panel.append(nodes[i]); });
    panels.append(panel);
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'tab';
    button.textContent = group.label;
    button.setAttribute('role', 'tab');
    button.id = `detail-tab-${index}`;
    button.setAttribute('aria-controls', panel.id);
    button.setAttribute('aria-selected', index === 0 ? 'true' : 'false');
    button.tabIndex = index === 0 ? 0 : -1;
    button.onclick = () => show(index, true);
    button.onkeydown = e => {
      const next = e.key === 'ArrowRight' ? (index + 1) % groups.length
        : e.key === 'ArrowLeft' ? (index + groups.length - 1) % groups.length
        : e.key === 'Home' ? 0 : e.key === 'End' ? groups.length - 1 : null;
      if (next === null) return;
      e.preventDefault();
      show(next, true);
      buttons[next].focus();
    };
    bar.append(button);
    buttons.push(button);
  });
  head.after(bar);
  bar.after(panels);
  const selected = groups.findIndex(group => group.label === activeRoute().tab);
  show(selected < 0 ? 0 : selected);
}
function empty(text) { return `<div class="empty">${esc(text)}</div>`; }
function statusBadge(s) {
  const ok = ['ACTIVE','ONLINE','SUCCEEDED','RUNNING','APPROVED','PASSED','READY'].includes(s);
  const warn = ['DEBUG','QUEUED','RECOVERING','PENDING'].includes(s);
  const failed = ['FAILED','ERROR','REJECTED'].includes(s);
  const cls = failed ? 'danger' : ok ? 'ok' : warn ? 'warn' : 'gray';
  return `<span class="badge ${cls}">${esc(s || '-')}</span>`;
}
function runtimeLabel(k) { return ({container:'Container', cube:'Cube microVM', vm:'VM'}[k] || k || '-'); }
function protocolLabel(p) { return ({http:'HTTP', mcp:'MCP', a2a:'A2A', agui:'AG-UI'}[p] || String(p || '').toUpperCase()); }
function approvalPolicy(a) {
  const payload = a.payload || {};
  const meta = payload._policy || {};
  const layer = meta.layer ?? payload.layer ?? '-';
  const setVersion = meta.policy_set_version ?? payload.policy_set_version;
  const setName = meta.policy_set_name ?? payload.policy_set_name;
  const version = setVersion != null
    ? `策略集「${setName || (meta.policy_set_id ?? payload.policy_set_id)}」r${setVersion}`
    : (meta.version ?? payload.versions?.tenant ?? payload.versions?.platform ?? '-');
  const reason = meta.reason || payload.reason || payload.code || payload.url || '策略要求人工确认';
  return {layer, version, reason};
}
function modeLabel(m) { return ({configured:'Managed 标准 Loop', byo:'BYO 单文件', byo_image:'BYO 镜像'}[m] || m || '-'); }
function serviceModeLabel(m) { return ({service:'Agent as a Service', session:'Agent as a Session', worker:'Agent as a Worker'}[m] || m || '-'); }

function lifecycleActions(kind, item) {
  if (item.state === 'DELETED') return '<span class="small muted">已删除</span>';
  const offline = item.state === 'OFFLINE' || item.state === 'DISABLED';
  const noun = kind === 'applications' ? '停用' : '下线';
  return `<button class="btn small ${offline ? '' : 'danger'}" data-lifecycle-kind="${kind}" data-lifecycle-id="${esc(item.id)}" data-lifecycle-action="${offline ? 'restore' : 'offline'}">${offline ? '恢复' : noun}</button>${offline ? `<button class="btn small danger" data-lifecycle-kind="${kind}" data-lifecycle-id="${esc(item.id)}" data-lifecycle-action="delete">删除</button>` : ''}`;
}
function bindLifecycle(refresh) {
  $$('[data-lifecycle-action]').forEach(button => button.onclick = async () => {
    const {lifecycleKind: kind, lifecycleId: id, lifecycleAction: action} = button.dataset;
    const title = action === 'delete' ? '删除资源' : action === 'restore' ? '恢复资源' : kind === 'applications' ? '停用应用' : '下线资源';
    const impact = action === 'delete' ? '删除后不能恢复。历史会话、版本和审计记录保留；仍有引用、活动会话或未释放资源时会拒绝删除。' : action === 'restore' ? (kind === 'applications' ? '恢复应用后需要重新签发凭据，已撤销的凭据不会恢复。' : '恢复后允许新的使用和调用。') : kind === 'applications' ? '立即撤销该应用的全部有效凭据，并阻止新调用。已提交的任务继续完成；恢复后需重新签发凭据。' : ['skills','knowledge'].includes(kind) ? '下线后不能新增绑定。已有智能体版本仍可使用固定的能力版本；能力内容和历史记录保留。' : '下线后阻止新的使用和调用。已提交的任务继续完成，历史记录保留。';
    let usage = '';
    if (['skills','knowledge'].includes(kind)) {
      try { const report = (await get(`/api/components/${kind}/${id}/impact`)) || {};
        const references = Array.isArray(report.references) ? report.references : [];
        usage = `<h3>使用方 · ${report.reference_count ?? references.length}</h3>${references.length ? `<div class="impact-list">${references.map(r=>`<div><b>${esc(r.kind)}</b><span>${esc(r.name)}</span><code>${esc(r.id)}</code></div>`).join('')}</div>` : '<p class="muted">当前没有引用。</p>'}`;
      } catch (e) { return toast(e.message); }
    }
    modal(title, `<p>${impact}</p>${usage}<div id="lifecycle-error" class="notice warn hidden" role="alert"></div>`, `<button class="btn ${action === 'restore' ? 'primary' : 'danger'}" id="confirm-lifecycle">确认${title}</button>`);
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
  const [agents, deployments, sessions, usage, ops, approvals] = await Promise.all([
    get('/api/agents'), get('/api/deployments'), get('/api/sessions'), get('/api/usage'),
    get('/api/ops/overview').catch(() => ({})),
    get('/api/approvals?state=PENDING').catch(() => ({items: []})),
  ]);
  const as = agents.items || [], ds = (deployments.items || []).filter(d => d.state !== 'DELETED'), ss = sessions.items || [];
  const activeDs = ds.filter(d => d.state === 'ACTIVE');
  const activeSessions = ss.filter(s => s.state === 'ACTIVE');
  const pending = approvals.items || [];
  const opsFailed = ops.failed || [];
  const totals = usage.totals || {};
  const turnCount = Number(totals.turn || 0);
  const modelCount = Number(totals.model_call || 0);
  const jobs = ops.jobs || {};
  const queueText = Object.entries(jobs).map(([k, v]) => `${k} ${v}`).join(' · ') || '空闲';
  const pendingRows = pending.slice(0, 5).map(a => {
    const policy = approvalPolicy(a);
    return `<div class="listrow"><div><b>${esc(a.kind || 'approval')} · 待审批</b><span>${esc(String(policy.reason).slice(0, 90))}</span></div><span class="badge warn">${esc(policy.layer)}</span></div>`;
  }).join('');
  const failedRows = opsFailed.slice(0, 5).map(j => `<div class="listrow"><div><b>${esc(j.kind)}</b><span>${esc((j.error || '失败原因未记录').slice(0, 90))}</span></div><span class="tiny muted">${new Date(j.updated_at).toLocaleString()}</span></div>`).join('');
  view.innerHTML = pageHead('概览', '面向企业的智能体构建与运行平台。当前为单区域受控版本：资源入口、运行异常与待办均来自真实 API，未接入的计费、工单与多地域不提供假入口。',
      '<button class="btn" id="overview-refresh">刷新数据</button><button class="btn primary" data-nav="services" data-id="new">创建 Runtime</button>') +
    `<div class="stats">
      <div class="stat"><span>智能体运行时</span><b>${activeDs.length}</b><small>ACTIVE · 共 ${ds.length} 个 Runtime</small></div>
      <div class="stat"><span>活动会话</span><b>${activeSessions.length}</b><small>共 ${ss.length} 个会话</small></div>
      <div class="stat"><span>轮次用量</span><b>${turnCount}</b><small>模型调用 ${modelCount} 次</small></div>
      <div class="stat"><span>待处理审批</span><b>${pending.length}</b><small>${opsFailed.length ? '近期失败任务 ' + opsFailed.length : '近期无失败任务'}</small></div>
    </div>
    <div class="overview-grid">
      <div class="card"><div class="overview-card-title"><span>运行观测</span><button class="btn text" data-nav="usage">查看用量与审计</button></div>
        <div class="stats" style="margin:0 0 12px">
          <div class="stat"><span>活动轮次</span><b>${ops.active_turns ?? 0}</b><small>QUEUED / RUNNING / RECOVERING</small></div>
          <div class="stat"><span>队列</span><b style="font-size:15px;line-height:1.4">${esc(queueText)}</b><small>账本任务状态</small></div>
          <div class="stat"><span>释放待处理</span><b>${ops.release_pending ?? 0}</b><small>运行资源回收</small></div>
          <div class="stat"><span>运行实例条目</span><b>${ops.runtime_entries ?? 0}</b><small>含预热池</small></div>
        </div>
        <h3>近期失败任务</h3>
        ${failedRows ? `<div class="list">${failedRows}</div>` : '<div class="small muted">最近没有失败任务。</div>'}
      </div>
      <div class="card"><div class="overview-card-title"><span>资源分布</span><button class="btn text" data-nav="services">查看运行时</button></div>
        ${[['智能体运行时', activeDs.length, ds.length || 1], ['Agent Harness', as.length, Math.max(as.length, 1)], ['活动会话', activeSessions.length, Math.max(ss.length, 1)], ['待处理审批', pending.length, Math.max(pending.length, 1)]].map(([label, val, total]) =>
          `<div class="resource-bar"><div><div class="meta"><b>${label}</b><span>${val} / ${total}</span></div><div class="metricline"><i style="width:${Math.max(4, Math.round(Number(val) / Number(total || 1) * 100))}%"></i></div></div><strong>${val}</strong></div>`).join('')}
      </div>
    </div>
    <div class="overview-grid">
      <div class="card"><div class="overview-card-title"><span>最近 Runtime</span><button class="btn text" data-nav="services">查看全部</button></div>
        ${ds.length ? `<table class="table no-tools"><thead><tr><th>Runtime</th><th>状态</th><th>当前修订</th><th>创建</th><th></th></tr></thead><tbody>${ds.slice(-6).reverse().map(d => `<tr><td><div class="name-cell"><b>${esc(d.name)}</b><span class="id">${esc(d.id)}</span></div></td><td>${statusBadge(d.state)}</td><td>r${d.generation}</td><td>${new Date(d.created_at).toLocaleString()}</td><td><button class="btn text" data-nav="services" data-id="${esc(d.id)}">打开</button></td></tr>`).join('')}</tbody></table>` : empty('还没有 Runtime。先创建智能体并发布版本，再创建 Runtime。')}
      </div>
      <div class="card"><div class="overview-card-title"><span>快速开始</span></div>
        <div class="quick-list">
          <button class="quick-item" data-nav="services" data-id="new"><span class="quick-icon">＋</span><div><strong>创建 Runtime</strong><small>从已发布 Harness 版本或容器镜像配置运行服务</small></div><em>›</em></button>
          <button class="quick-item" data-nav="agents"><span class="quick-icon">H</span><div><strong>构建 Agent Harness</strong><small>创建智能体、编辑指令与能力并发布不可变版本</small></div><em>›</em></button>
          <button class="quick-item" data-nav="apps"><span class="quick-icon">A</span><div><strong>接入外部应用</strong><small>绑定服务、签发凭据并提供 HTTP / MCP / A2A 入口</small></div><em>›</em></button>
          <button class="quick-item" data-nav="usage"><span class="quick-icon">↗</span><div><strong>查看用量与审计</strong><small>核对租户、服务、模型与运行观测</small></div><em>›</em></button>
        </div>
      </div>
    </div>
    <div class="card"><div class="overview-card-title"><span>待办与审批</span><button class="btn text" data-nav="session-stores">前往会话管理</button></div>
      ${pendingRows || '<div class="small muted">当前没有待处理审批。</div>'}
    </div>`;
  $('#overview-refresh').onclick = () => route();
  bindNav();
}

async function renderAgents() {
  setCrumb('Agent Harness');
  const {agents} = await loadAgentMaps();
  view.innerHTML = pageHead('Agent Harness（智能体与版本）', 'Agent Harness 是智能体的构建与装配资产：保存指令、模型与能力并发布不可变版本；Runtime（智能体服务）固定引用已发布版本，提供稳定 Endpoint、会话与运行治理。', '<button class="btn primary" id="new-agent">创建智能体</button>') +
    `<div class="card hidden" id="new-agent-box" style="margin-bottom:16px"><h2>新建智能体</h2><div class="formgrid"><div class="field"><label for="new-name">名称</label><input class="input" id="new-name" placeholder="例如：销售分析助手"></div><div class="field"><label for="new-kind">运行实例类型</label><select class="select" id="new-kind"><option value="container">Container</option><option value="cube">microVM</option><option value="vm">VM</option></select></div></div><div class="form-actions"><button class="btn primary" id="create-agent">创建并编辑</button><button class="btn" id="cancel-new-agent" type="button">取消</button></div></div>
    <div class="card">${agents.length ? `<table class="table"><thead><tr><th>名称</th><th>运行实例</th><th>状态</th><th>操作</th></tr></thead><tbody>${agents.map(a => `<tr><td><b>${esc(a.name)}</b></td><td>${runtimeLabel(a.runtime_kind)}</td><td>${statusBadge(a.state || 'ACTIVE')}</td><td><div class="actions"><button class="btn small" data-edit="${a.id}">编辑</button>${lifecycleActions('agents', a)}</div></td></tr>`).join('')}</tbody></table>` : empty('还没有智能体。从“创建智能体”开始。')}</div>`;
  $('#new-agent').onclick = () => $('#new-agent-box').classList.toggle('hidden');
  $('#cancel-new-agent').onclick = () => { $('#new-agent-box').classList.add('hidden'); $('#new-name').value = ''; };
  $('#create-agent').onclick = async () => {
    const name = $('#new-name').value.trim();
    if (!name) return toast('请输入名称');
    const button = $('#create-agent');
    button.disabled = true;
    try {
      const d = await post('/api/agents', {name, runtime_kind: $('#new-kind').value, spec: {}});
      nav('agents', d.id);
    } catch (e) { toast(e.message); } finally { button.disabled = false; }
  };
  $$('[data-edit]').forEach(b => b.onclick = () => nav('agents', b.dataset.edit));
  bindLifecycle(() => renderAgents());
  bindNav();
}

async function capabilityOptions() {
  const out = {skills: [], knowledge: [], knowledge_bases: [], knowledge_base_by_version: {}, mcp: {tools: []}};
  try {
    const skills = (await get('/api/skills')).items || [];
    for (const s of skills.filter(s => s.state === 'ACTIVE')) {
      const vs = (await get(`/api/skills/${s.id}/versions`)).items || [];
      for (const v of vs.filter(v => v.state === 'ACTIVE')) out.skills.push({id: v.id, label: `${s.name} · v${v.seq || v.revision || '?'}`, state: v.state});
    }
  } catch (e) {}
  try {
    const bases = (await get('/api/knowledge/bases')).items || [];
    const activeBases = bases.filter(b => b.state === 'ACTIVE');
    out.knowledge_bases = activeBases.map(b => ({
      id: b.id,
      name: b.name,
      label: `${b.name} · ${b.documents} 篇文档` +
        (b.ready_documents != null ? ` · ${b.ready_documents} 篇就绪` : '') +
        (b.chunk_count != null ? ` · ${b.chunk_count} 块` : ''),
      state: b.state, documents: b.documents,
      ready_documents: b.ready_documents, chunk_count: b.chunk_count,
    }));
    const activeBaseIds = new Set(activeBases.map(b => b.id));
    const kn = (await get('/api/knowledge')).items || [];
    for (const k of kn.filter(k => k.state === 'ACTIVE')) {
      const vs = (await get(`/api/knowledge/${k.id}/versions`)).items || [];
      for (const v of vs.filter(v => v.state === 'ACTIVE')) {
        out.knowledge.push({id: v.id, label: `${k.base_name ? k.base_name + ' / ' : ''}${k.title} · v${v.seq || '?'}`, state: v.state});
        if (k.base_id && activeBaseIds.has(k.base_id)) out.knowledge_base_by_version[v.id] = k.base_id;
      }
    }
  } catch (e) {}
  return out;
}

async function renderAgent(id) {
  setCrumb('Agent Harness');
  const [agent, draftResp, versionsResp, publicationsResp, deploymentsResp, options, imagesResp, mcpCatalogResp, sandboxResp] = await Promise.all([
    get('/api/agents/' + id), get('/api/agents/' + id + '/draft'),
    get('/api/agents/' + id + '/versions'), get('/api/agents/' + id + '/publications'),
    get('/api/agents/' + id + '/deployments'), capabilityOptions(),
    get('/api/images/deployable').catch(() => ({items: [], deploy_enabled: false})),
    get('/api/mcp/catalog').catch(() => ({items: [], enabled: false})),
    get('/api/sandbox-services/bindable').catch(() => ({items: []}))
  ]);
  const deployables = imagesResp.items || [];
  const imageDeployEnabled = imagesResp.deploy_enabled === true;
  const mcpCatalog = mcpCatalogResp.items || [];
  const sandboxBindable = sandboxResp.items || [];
  const draft = draftResp.draft || {};
  const versions = versionsResp.items || [];
  const pubs = publicationsResp.items || [];
  const deps = deploymentsResp.items || [];
  const caps = draft.capabilities || {};
  const boundToolIds = caps.tool_version_ids || [];
  const tools = caps.tools || {};
  const sandboxToolOptions = [
    {id: 'builtin-code-v1', kind: 'code', label: '内置 Code 工具',
     tools: ['code_run'], toolIds: ['builtin-code-v1']},
    {id: 'builtin-browser-v1', kind: 'browser', label: '内置 Browser 工具',
     tools: ['browser_open'], toolIds: ['builtin-browser-v1']},
    ...sandboxBindable.flatMap(s => s.versions
      .filter(v => v.state === 'ACTIVE' && v.execution_enabled
                && (v.tool_version_ids || []).length)
      .map(v => ({id: v.id, kind: s.template,
                  label: `${s.name} · v${v.seq}`,
                  tools: v.tools || [],
                  toolIds: v.tool_version_ids})))
  ];
  const sandboxOptionById = new Map(sandboxToolOptions.map(o => [o.id, o]));
  const boundToolSet = new Set(boundToolIds);
  let sandboxSlotIds = sandboxToolOptions
    .filter(o => (o.toolIds || []).some(id => boundToolSet.has(id)))
    .map(o => o.id);
  if (!sandboxSlotIds.length) {
    if (tools.code) sandboxSlotIds.push('builtin-code-v1');
    if (tools.browser) sandboxSlotIds.push('builtin-browser-v1');
  }
  if (!sandboxSlotIds.length) sandboxSlotIds = [''];
  const renderSandboxSlots = () => {
    const host = $('#sandbox-slots');
    if (!host) return;
    const used = index => {
      const names = new Set();
      sandboxSlotIds.forEach((id, i) => {
        if (i === index || !id) return;
        const option = sandboxOptionById.get(id);
        (option?.tools || []).forEach(name => names.add(name));
      });
      return names;
    };
    host.innerHTML = sandboxSlotIds.map((id, index) => {
      const blocked = used(index);
      const current = sandboxOptionById.get(id);
      const options = sandboxToolOptions.filter(o => {
        if (o.id === id) return true;
        return !(o.tools || []).some(name => blocked.has(name));
      });
      const missing = id && !current;
      return `<div class="row" style="gap:8px;align-items:center;margin-bottom:8px">
        <select class="select sandbox-slot" data-index="${index}" style="flex:1;max-width:520px">
          <option value="">未启用</option>
          ${missing ? `<option value="${esc(id)}" selected>已下线或不可用 · ${esc(id.slice(0, 12))}</option>` : ''}
          ${options.map(o => `<option value="${esc(o.id)}" ${o.id === id ? 'selected' : ''}>${esc(o.label)} · ${esc((o.tools || []).join(','))}</option>`).join('')}
        </select>
        <button type="button" class="btn small" data-sandbox-remove="${index}" ${sandboxSlotIds.length === 1 ? 'disabled' : ''}>移除</button>
      </div>`;
    }).join('') + (sandboxSlotIds.length < 4 ? '<div class="small muted">可继续添加槽位；已选工具不会在其它槽位重复出现。</div>' : '');
    $$('.sandbox-slot', host).forEach(sel => sel.onchange = () => {
      sandboxSlotIds[Number(sel.dataset.index)] = sel.value;
      renderSandboxSlots();
    });
    $$('[data-sandbox-remove]', host).forEach(btn => btn.onclick = () => {
      sandboxSlotIds.splice(Number(btn.dataset.sandboxRemove), 1);
      if (!sandboxSlotIds.length) sandboxSlotIds = [''];
      renderSandboxSlots();
    });
    const add = $('#sandbox-add-slot');
    if (add) add.disabled = sandboxSlotIds.length >= 4 || !sandboxToolOptions.length;
  };
  const boundExternal = caps.mcp_external || [];
  let refreshMcpBinding = false;
  let mcpSlots = boundExternal.length
    ? boundExternal.map(b => ({server_id: b.server_id, tools: [...(b.tools || [])]}))
    : [{server_id: '', tools: []}];
  const renderMcpSlots = () => {
    const host = $('#mcp-slots');
    if (!host) return;
    const used = index => new Set(mcpSlots
      .filter((slot, i) => i !== index && slot.server_id)
      .map(slot => slot.server_id));
    host.innerHTML = mcpSlots.map((slot, index) => {
      const blocked = used(index);
      const current = mcpCatalog.find(s => s.id === slot.server_id);
      const servers = mcpCatalog.filter(s => !blocked.has(s.id));
      const missing = slot.server_id && !current;
      const tools = (current?.tools || []);
      return `<div class="card" style="padding:10px;margin-bottom:8px">
        <div class="row" style="gap:8px;align-items:center">
          <select class="select mcp-slot-server" data-index="${index}" style="flex:1;max-width:420px">
            <option value="">选择 MCP 服务</option>
            ${missing ? `<option value="${esc(slot.server_id)}" selected>已下线或不可用 · ${esc(slot.server_id.slice(0, 12))}</option>` : ''}
            ${servers.map(s => `<option value="${esc(s.id)}" ${s.id === slot.server_id ? 'selected' : ''}>${esc(s.name)} · ${(s.tools || []).length} 个工具</option>`).join('')}
          </select>
          <button type="button" class="btn small" data-mcp-slot-remove="${index}" ${mcpSlots.length === 1 ? 'disabled' : ''}>移除</button>
        </div>
        ${current ? `<div class="row" style="margin-top:8px">${tools.map(t => `<label class="chip"><input type="checkbox" class="mcp-slot-tool" data-index="${index}" data-name="${esc(t.name)}" ${slot.tools.includes(t.name) ? 'checked' : ''}> ${esc(t.name)}</label>`).join('') || '<span class="small muted">目录为空，请先在 MCP 页面刷新</span>'}</div>` : ''}
      </div>`;
    }).join('') + (mcpSlots.length < 3 ? '<div class="small muted">最多 3 个 MCP 服务槽位；同一服务不能在多个槽位重复选择。</div>' : '');
    $$('.mcp-slot-server', host).forEach(sel => sel.onchange = () => {
      const index = Number(sel.dataset.index);
      mcpSlots[index] = {server_id: sel.value, tools: []};
      renderMcpSlots();
    });
    $$('.mcp-slot-tool', host).forEach(box => box.onchange = () => {
      const index = Number(box.dataset.index);
      const slot = mcpSlots[index];
      if (!slot) return;
      if (box.checked) { if (!slot.tools.includes(box.dataset.name)) slot.tools.push(box.dataset.name); }
      else slot.tools = slot.tools.filter(name => name !== box.dataset.name);
    });
    $$('[data-mcp-slot-remove]', host).forEach(btn => btn.onclick = () => {
      mcpSlots.splice(Number(btn.dataset.mcpSlotRemove), 1);
      if (!mcpSlots.length) mcpSlots = [{server_id: '', tools: []}];
      renderMcpSlots();
    });
    const add = $('#mcp-add-slot');
    if (add) add.disabled = mcpSlots.length >= 3 || mcpCatalog.length === 0;
  };
  const approvalTools = (caps.approval || {}).tools || {};
  const memory = caps.memory || {};
  const slots = caps.slot_policy || {};
  const sandboxKinds = slots.sandbox_kinds || [];
  const supports = {
    mcp: (slots.mcp_max ?? 0) > 0 || (caps.mcp_external || []).length > 0,
    sandbox: (slots.sandbox_max ?? 0) > 0 || (caps.tool_version_ids || []).length > 0,
    knowledge: (slots.knowledge_max ?? 0) > 0 || (caps.knowledge_version_ids || []).length > 0,
    skills: (slots.skill_max ?? 0) > 0 || (caps.skill_version_ids || []).length > 0,
    code: sandboxKinds.includes('code') || !!((caps.tools || {}).code),
    browser: sandboxKinds.includes('browser') || !!((caps.tools || {}).browser)
  };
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
          <div id="image-box" class="${draft.mode==='byo_image'?'':'hidden'}"><div class="formgrid"><div class="field"><label>镜像版本</label><select class="select" id="image-version"></select></div></div><input type="hidden" id="image-ref" value="${esc(draft.image_ref || '')}"><input type="hidden" id="image-digest" value="${esc(draft.image_digest || '')}"><div class="hint" id="image-hint">只显示扫描通过、已批准且运行时匹配的目录版本；<span class="link" data-nav="images">管理镜像仓库</span>。</div></div>
        </div>
        <div class="card" id="sec-cap"><h2>能力绑定</h2>
          <div class="cap"><div><b>Memory</b><span>会话与长期记忆；按应用/最终用户隔离</span></div><div class="row"><label class="chip"><input type="checkbox" id="mem-session" ${memory.session?'checked':''}> 会话</label><label class="chip"><input type="checkbox" id="mem-long" ${memory.long_term?'checked':''}> 长期</label><label class="chip"><input type="checkbox" id="mem-auto" ${memory.auto_extract?'checked':''}> 自动抽取候选</label><label>抽取范围 <select class="select" id="mem-scope"><option value="long_term" ${memory.scope !== 'session'?'selected':''}>长期</option><option value="session" ${memory.scope === 'session'?'selected':''}>会话</option></select></label></div></div>
          <div class="cap"><div><b>能力支持</b><span>智能体只声明是否支持；具体 MCP、沙箱、知识库、技能版本在创建服务时绑定。</span></div>
            <div class="row" style="margin-bottom:10px">
              <label class="chip"><input type="checkbox" id="sup-mcp" ${supports.mcp?'checked':''}> 支持 MCP</label>
              <label class="chip"><input type="checkbox" id="sup-sandbox" ${supports.sandbox?'checked':''}> 支持沙箱工具</label>
              <label class="chip"><input type="checkbox" id="sup-knowledge" ${supports.knowledge?'checked':''}> 知识库</label>
              <label class="chip"><input type="checkbox" id="sup-skills" ${supports.skills?'checked':''}> 技能</label>
            </div>
            <div class="formgrid">
              <div class="field"><label for="slot-sandbox-max">沙箱工具上限</label><input class="input" id="slot-sandbox-max" type="number" min="0" max="20" value="${esc(slots.sandbox_max ?? (supports.sandbox ? 4 : 0))}"></div>
              <div class="field"><label for="slot-mcp-max">MCP 服务上限</label><input class="input" id="slot-mcp-max" type="number" min="0" max="10" value="${esc(slots.mcp_max ?? (supports.mcp ? 3 : 0))}"></div>
              <div class="field"><label for="slot-knowledge-max">知识库上限</label><input class="input" id="slot-knowledge-max" type="number" min="0" max="50" value="${esc(slots.knowledge_max ?? (supports.knowledge ? 10 : 0))}"></div>
              <div class="field"><label for="slot-skill-max">技能版本上限</label><input class="input" id="slot-skill-max" type="number" min="0" max="100" value="${esc(slots.skill_max ?? (supports.skills ? 20 : 0))}"></div>
            </div>
          </div>
          <div class="cap"><div><b>工具审批</b><span>调用前等待人工批准（会话页审批）</span></div><div class="row"><label class="chip"><input type="checkbox" id="appr-code" ${approvalTools.code?'checked':''}> 代码工具</label><label class="chip"><input type="checkbox" id="appr-browser" ${approvalTools.browser?'checked':''}> Browser</label><label class="chip"><input type="checkbox" id="appr-mcp" ${approvalTools.mcp_external?'checked':''}> 外部 MCP</label></div></div>
        </div>
        <div class="card" id="sec-model"><h2>模型与策略</h2><dl class="kv"><dt>模型连接</dt><dd>平台统一连接（只读）</dd><dt>网络策略</dt><dd>平台统一受控出口（只读）</dd><dt>数据范围</dt><dd>会话工作区；按 owner/应用/最终用户隔离</dd></dl><div class="notice" style="margin-top:10px">模型连接和网络策略是平台级配置，不是每个版本独立可编辑的字段。</div></div>
        <div class="card" id="sec-loop"><h2>Loop 预算</h2>
          <div class="formgrid">
            <div class="field"><label for="loop-steps">最大步骤数</label><input class="input" id="loop-steps" type="number" min="1" max="12" value="${esc(loop.max_steps ?? 6)}"></div>
            <div class="field"><label for="loop-model">最大模型调用数</label><input class="input" id="loop-model" type="number" min="1" max="24" value="${esc(loop.max_model_calls ?? 6)}"></div>
            <div class="field"><label for="loop-tools">最大工具调用数</label><input class="input" id="loop-tools" type="number" min="1" max="64" value="${esc(loop.max_tool_calls ?? 12)}"></div>
            <div class="field"><label for="loop-timeout">超时秒数</label><input class="input" id="loop-timeout" type="number" min="30" max="7200" placeholder="平台默认" value="${esc(loop.timeout_seconds ?? '')}"></div>
          </div>
          <div class="formgrid" style="margin-top:10px">
            <div class="field"><label for="loop-mode">Loop 模式</label><select class="select" id="loop-mode">
              <option value="standard" ${(loop.mode||'standard')==='standard'?'selected':''}>标准单代理</option>
              <option value="plan_execute" ${loop.mode==='plan_execute'?'selected':''}>计划-执行</option>
              <option value="supervisor" ${loop.mode==='supervisor'?'selected':''}>主从协作</option>
              <option value="router" ${loop.mode==='router'?'selected':''}>路由分派</option>
            </select></div>
            <div class="field"><label>生成后自检</label><label class="chip"><input type="checkbox" id="loop-selfcheck" ${loop.self_check?'checked':''}> 回答前再自检一次</label></div>
            <div class="field"><label for="loop-delegations">最大委派次数</label><input class="input" id="loop-delegations" type="number" min="1" max="8" value="${esc(loop.max_delegations ?? 4)}"></div>
            <div class="field"><label for="loop-workspace">工作区工具</label><select class="select" id="loop-workspace">
              <option value="read_write" ${(loop.workspace_mode||'read_write')==='read_write'?'selected':''}>读写文件（默认）</option>
              <option value="read" ${loop.workspace_mode==='read'?'selected':''}>只读文件</option>
              <option value="off" ${loop.workspace_mode==='off'?'selected':''}>关闭</option>
            </select><div class="hint">控制 Loop 是否暴露 read_file / write_file；不会自动生成 report.md</div></div>
          </div>
          <div id="loop-subagents" class="hidden" style="margin-top:12px"><h3>子代理</h3><div class="small muted" style="margin-bottom:8px">每个子代理拥有独立消息上下文、步骤预算与隔离工作区；主代理可通过 delegate 的 tasks 一次并行扇出最多 4 个子任务。</div><div id="subagent-rows"></div><button class="btn small" id="add-subagent">添加子代理</button></div>
          <div id="loop-routes" class="hidden" style="margin-top:12px"><h3>路由角色</h3><div id="route-rows"></div><button class="btn small" id="add-route">添加角色</button></div>
        </div>
        <div class="card" id="sec-versions"><h2>版本与发布</h2><div class="small muted">“保存为新版本”只创建不可变版本；在版本行点“发布”后才进入 ONLINE，之后才能部署服务。</div><div class="row" style="margin-top:10px"><button class="btn primary" id="create-version">保存为新版本</button></div><div id="version-msg" class="small muted" style="margin-top:8px"></div>
          ${liveVersions.length ? `<table class="table" style="margin-top:12px"><thead><tr><th>版本</th><th>方式</th><th>发布状态</th><th>操作</th></tr></thead><tbody>${liveVersions.map(v => { const pub = pubByVersion[v.id]; return `<tr><td>v${v.seq}</td><td>${esc(modeLabel(v.mode))}</td><td>${pub ? statusBadge(pub.state) : '<span class="badge gray">未发布</span>'}</td><td>${pub ? `<div class="actions">${pub.state === 'ONLINE' ? `<button class="btn small" data-deploy="${pub.id}">部署服务</button>` : ''}${lifecycleActions('publications', pub)}</div>` : `<button class="btn small" data-publish="${v.id}">发布</button>`}</td></tr>`; }).join('')}</tbody></table>` : '<div class="small muted" style="margin-top:10px">还没有版本。</div>'}
          ${versions.some(v=>v.debug) ? '<div class="small muted" style="margin-top:8px">调试快照不列入普通版本。</div>' : ''}
        </div>
        <div class="card" id="sec-services"><h2>服务</h2>${deps.length ? `<div class="list">${deps.map(d => `<div class="listrow"><div><b>${esc(d.name)}</b><span>r${d.generation} · v${versions.find(v=>v.id===d.active_version_id)?.seq || '?'} · ${d.state}</span></div><div class="actions"><button class="btn small" data-service="${d.id}">详情</button><button class="btn small" data-session="${d.id}" ${d.state !== 'ACTIVE' ? 'disabled' : ''}>新会话</button></div></div>`).join('')}</div>` : '<div class="small muted">还没有服务。先发布版本，再部署服务。</div>'}</div>
        <div class="card" id="sec-debug"><h2>调试草稿</h2><p class="muted">保存当前配置并创建独立调试会话，验证指令、代码和能力绑定。</p><div class="notice">调试快照不会发布为正式版本，也不会切换现有服务。</div><div class="row" style="margin-top:20px"><button class="btn primary" id="tab-debug">保存并开始调试</button></div></div>
     </div>`;
  bindNav();
  renderMcpSlots();
  $('#mcp-add-slot')?.addEventListener('click', () => {
    if (mcpSlots.length >= 3) return toast('最多 3 个 MCP 槽位');
    mcpSlots.push({server_id: '', tools: []});
    renderMcpSlots();
  });
  renderSandboxSlots();
  $('#sandbox-add-slot')?.addEventListener('click', () => {
    if (sandboxSlotIds.length >= 4) return toast('最多 4 个沙箱槽位');
    sandboxSlotIds.push('');
    renderSandboxSlots();
  });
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
  const imageVersion = $('#image-version');
  const syncImages = () => {
    const runtime = $('#runtime').value;
    const current = $('#image-digest').value;
    const versions = deployables.filter(v => v.runtime_kind === runtime);
    const known = versions.some(v => v.digest === current);
    imageVersion.innerHTML = (current && !known
        ? `<option value="">当前选择：${esc(($('#image-ref').value || '未命名').split('/').pop())} · ${esc(shortDigest(current))}（不在目录/未批准）</option>`
        : (versions.length ? '' : '<option value="">暂无可用镜像</option>'))
      + versions.map(v => `<option value="${esc(v.id)}" ${v.digest === current ? 'selected' : ''}>${esc(v.repository_name || v.namespace)} · ${esc(shortDigest(v.digest))}</option>`).join('');
    $('#image-hint').innerHTML = (imageDeployEnabled
        ? '只显示扫描通过、已批准且运行时匹配的目录版本；'
        : '<span class="notice warn" style="display:inline-block;margin-bottom:6px">目录镜像的节点拉取通道尚未启用，当前仅 allowlist 内镜像可保存部署。</span>')
      + '<span class="link" data-nav="images">管理镜像仓库</span>。';
    $$('#image-hint [data-nav]').forEach(b => b.onclick = () => nav(b.dataset.nav));
  };
  imageVersion.onchange = () => {
    const picked = deployables.find(v => v.id === imageVersion.value);
    if (picked) {
      $('#image-ref').value = registryHost() + '/' + picked.namespace;
      $('#image-digest').value = picked.digest;
    }
  };
  $('#runtime').onchange = syncImages;
  syncImages();
  const loopToolOptions = [];
  if (tools.code) loopToolOptions.push('code_run');
  if (tools.browser) loopToolOptions.push('browser_open');
  if ((knIds || []).length) loopToolOptions.push('knowledge_search');
  if (((mcp || {}).tools || []).length || (caps.mcp_external || []).length) loopToolOptions.push('mcp_call');
  if (memory.session || memory.long_term) loopToolOptions.push('memory_get', 'memory_put', 'memory_delete');
  const personaHtml = (kind, item = {}) => {
    const isSub = kind === 'subagents';
    const picked = new Set(item.tools || []);
    return `<div class="card" data-persona style="margin-top:8px"><div class="formgrid">
      <div class="field"><label>名称</label><input class="input p-name" value="${esc(item.name || '')}" placeholder="researcher"></div>
      <div class="field"><label>说明</label><input class="input p-desc" value="${esc(item.description || '')}" placeholder="一句话职责"></div>
      ${isSub ? `<div class="field"><label>最大步数</label><input class="input p-steps" type="number" min="1" max="6" value="${esc(item.max_steps ?? 3)}"></div>` : ''}
      <div class="field"><label>&nbsp;</label><button class="btn small danger p-remove">移除</button></div>
    </div><div class="field" style="margin-top:6px"><label>职责提示词</label><textarea class="textarea p-prompt" style="min-height:70px">${esc(item.system_prompt || '')}</textarea></div>
    <div class="row" style="margin-top:6px"><span class="small muted">可用工具</span>${loopToolOptions.map(tool => `<label class="chip"><input type="checkbox" class="p-tool" value="${esc(tool)}" ${picked.has(tool) ? 'checked' : ''}> ${esc(tool)}</label>`).join('') || '<span class="small muted">当前没有可绑定工具</span>'}</div></div>`;
  };
  const renderPersonas = (kind) => {
    const container = kind === 'subagents' ? $('#subagent-rows') : $('#route-rows');
    const items = (loop[kind] || []);
    container.innerHTML = (items.length ? items : [{}]).map(item => personaHtml(kind, item)).join('');
    $$(kind === 'subagents' ? '#subagent-rows [data-persona]' : '#route-rows [data-persona]').forEach(row => {
      row.querySelector('.p-remove').onclick = () => { row.remove(); };
    });
  };
  const syncLoopMode = () => {
    const mode = $('#loop-mode').value;
    $('#loop-subagents').classList.toggle('hidden', mode !== 'supervisor');
    $('#loop-routes').classList.toggle('hidden', mode !== 'router');
    if (mode === 'supervisor' && !$('#subagent-rows').children.length) renderPersonas('subagents');
    if (mode === 'router' && !$('#route-rows').children.length) renderPersonas('routes');
  };
  $('#loop-mode').onchange = syncLoopMode;
  $('#add-subagent').onclick = () => {
    if ($('#subagent-rows').children.length >= 3) return toast('最多 3 个子代理');
    $('#subagent-rows').insertAdjacentHTML('beforeend', personaHtml('subagents'));
    const rows = $$('#subagent-rows [data-persona]');
    const row = rows[rows.length - 1];
    row.querySelector('.p-remove').onclick = () => row.remove();
  };
  $('#add-route').onclick = () => {
    if ($('#route-rows').children.length >= 5) return toast('最多 5 个路由角色');
    $('#route-rows').insertAdjacentHTML('beforeend', personaHtml('routes'));
    const rows = $$('#route-rows [data-persona]');
    const row = rows[rows.length - 1];
    row.querySelector('.p-remove').onclick = () => row.remove();
  };
  const collectPersonas = kind => $$(kind === 'subagents' ? '#subagent-rows [data-persona]' : '#route-rows [data-persona]').map(row => ({
    name: row.querySelector('.p-name').value.trim(),
    description: row.querySelector('.p-desc').value.trim(),
    system_prompt: row.querySelector('.p-prompt').value,
    tools: $$('.p-tool', row).filter(x => x.checked).map(x => x.value),
    ...(kind === 'subagents' ? {max_steps: Number(row.querySelector('.p-steps').value || 3)} : {}),
  })).filter(item => item.name);
  syncLoopMode();
  const syncSupportToggles = () => {
    const pairs = [['sup-sandbox', 'slot-sandbox-max', 4],
                   ['sup-mcp', 'slot-mcp-max', 3],
                   ['sup-knowledge', 'slot-knowledge-max', 10],
                   ['sup-skills', 'slot-skill-max', 20]];
    pairs.forEach(([checkId, inputId, fallback]) => {
      const check = $('#' + checkId), input = $('#' + inputId);
      if (!check || !input) return;
      input.disabled = !check.checked;
      if (!check.checked) input.value = 0;
      else if (Number(input.value) === 0) input.value = fallback;
    });
  };
  [ 'sup-sandbox', 'sup-mcp', 'sup-knowledge', 'sup-skills' ].forEach(id => {
    const el = $('#' + id); if (el) el.onchange = syncSupportToggles;
  });
  syncSupportToggles();
  const payload = () => {
    const mcpTools = $$('.mcp-tool').filter(x => x.checked).map(x => x.value);
    const sandboxPicked = $$('.sandbox-slot').map(x => x.value).filter(Boolean);
    const sandboxOptionsPicked = sandboxPicked
      .map(id => sandboxOptionById.get(id)).filter(Boolean);
    const sandboxTools = new Set(sandboxOptionsPicked
      .flatMap(o => o.tools || []));
    return {
      mode: mode.value, runtime_kind: $('#runtime').value,
      system_prompt: $('#system')?.value || '', source: $('#source')?.value || '',
      image_ref: $('#image-ref')?.value || '', image_digest: $('#image-digest')?.value || '',
      capabilities: {
        memory: {session: $('#mem-session').checked, long_term: $('#mem-long').checked,
                 auto_extract: $('#mem-auto').checked, scope: $('#mem-scope').value},
        skill_version_ids: [],
        knowledge_version_ids: [],
        mcp: {},
        mcp_external: [],
        tool_version_ids: [],
        tools: {code: false, browser: false},
        slot_policy: {
          sandbox_max: $('#sup-sandbox').checked ? Number($('#slot-sandbox-max').value || 0) : 0,
          mcp_max: $('#sup-mcp').checked ? Number($('#slot-mcp-max').value || 0) : 0,
          knowledge_max: $('#sup-knowledge').checked ? Number($('#slot-knowledge-max').value || 0) : 0,
          skill_max: $('#sup-skills').checked ? Number($('#slot-skill-max').value || 0) : 0},
        approval: {tools: {code: $('#appr-code').checked,
                           browser: $('#appr-browser').checked,
                           mcp_external: $('#appr-mcp').checked}},
        loop: {max_steps: Number($('#loop-steps').value), max_model_calls: Number($('#loop-model').value),
               max_tool_calls: Number($('#loop-tools').value),
               mode: $('#loop-mode').value, self_check: $('#loop-selfcheck').checked,
               workspace_mode: $('#loop-workspace').value,
               max_delegations: Number($('#loop-delegations').value || 4),
               subagents: collectPersonas('subagents'),
               routes: collectPersonas('routes'),
               ...($('#loop-timeout').value ? {timeout_seconds: Number($('#loop-timeout').value)} : {})}
      }
    };
  };
  const save = async () => {
    await post(`/api/agents/${id}/draft`, payload());
    toast('草稿已保存');
  };
  if ($('#refresh-mcp-bindings')) $('#refresh-mcp-bindings').onclick = () => { refreshMcpBinding = true; $('#mcp-binding-status').textContent = '待保存：按当前目录重新固定'; toast('下一次保存草稿将刷新 MCP 绑定；已发布版本保持原快照'); };
  $('#save').onclick = () => save().catch(e => toast(e.message));
  $('#create-version').onclick = async () => {
    try { await save(); const v = await post(`/api/agents/${id}/versions`, {}); toast(`已创建 v${v.seq}，请在版本行点“发布”`); nav('agents', id, {tab: 'versions'}); }
    catch (e) { $('#version-msg').textContent = e.message; }
  };
  $$('[data-publish], [data-deploy]').forEach(b => { b.disabled = !!agent.state && agent.state !== 'ACTIVE'; if (b.disabled) b.title = '请先恢复智能体'; });
  $$('[data-publish]').forEach(b => b.onclick = async () => {
    try { await post(`/api/agents/${id}/publications`, {version_id: b.dataset.publish}); toast('已发布'); nav('agents', id, {tab: 'versions'}); }
    catch (e) { toast(e.message); }
  });
  $$('[data-deploy]').forEach(b => b.onclick = () => {
    window.__serviceAgent = id;
    window.__servicePublication = b.dataset.deploy;
    nav('services', 'new');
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

async function renderVpcs() {
  setCrumb('VPC 网络');
  const data = await get('/api/vpcs').catch(() => ({items: []}));
  const items = data.items || [];
  view.innerHTML = pageHead('VPC 网络', '为服务提供 VPC 内网地址；VPC 由平台分配 VLAN 与网段，服务可在运行配置中选择。', '') +
    `<div class="card" style="margin-bottom:16px"><h2>创建 VPC</h2><div class="formgrid">
       <div class="field"><label for="vpc-name">名称</label><input class="input" id="vpc-name" placeholder="例如：prod-net"></div>
     </div><div class="row" style="margin-top:10px"><button class="btn primary" id="vpc-create">创建 VPC</button><span class="small muted">创建后等待节点就绪；服务运行配置中可直接选择。</span></div></div>
     <div class="card"><h2>VPC 列表</h2>${items.length ? `<table class="table"><thead><tr><th>名称</th><th>VLAN</th><th>网段</th><th>网关</th><th>就绪节点</th><th>状态</th><th>创建</th></tr></thead><tbody>${items.map(v => `<tr><td><b>${esc(v.name || v.id)}</b><div class="tiny muted mono">${esc(v.id)}</div></td><td>${v.vlan}</td><td class="mono">${esc(v.cidr)}</td><td class="mono">${esc(v.gateway)}</td><td>${v.ready_nodes ?? 0}</td><td>${statusBadge(v.state)}</td><td>${new Date(v.created_at).toLocaleString()}</td></tr>`).join('')}</tbody></table>` : empty('还没有 VPC。先创建一个，服务运行配置中即可选择。')}</div>`;
  $('#vpc-create').onclick = async () => {
    const name = $('#vpc-name').value.trim();
    if (!name) return toast('请输入 VPC 名称');
    const button = $('#vpc-create'); button.disabled = true;
    try {
      await post('/api/vpcs', {name});
      toast('VPC 已创建');
      await renderVpcs();
    } catch (e) { toast(e.message); button.disabled = false; }
  };
}

async function renderProject(id) {
  setCrumb('项目');
  const project = await get('/api/projects/' + id);
  const filesResp = await get('/api/projects/' + id + '/files').catch(() => ({items: []}));
  const projectFiles = filesResp.items || [];
  view.innerHTML = pageHead(project.name, 'Session 模式项目：同一项目、同一最终用户的长期记忆共享；会话按项目分组。',
    '<button class="btn" id="project-back">返回服务</button>') +
    `<div class="stats">
      <div class="stat"><span>状态</span><b class="small" style="font-size:13px">${esc(project.state)}</b><small>${esc(project.service_mode)}</small></div>
      <div class="stat"><span>会话</span><b>${(project.sessions || []).length}</b><small>按项目分组</small></div>
      <div class="stat"><span>外部引用</span><b class="small" style="font-size:12px">${esc(project.external_ref || '-')}</b><small>${esc(project.deployment_name)}</small></div>
    </div>
    <div class="card"><h2>会话</h2>${(project.sessions || []).length ? `<table class="table"><thead><tr><th>会话</th><th>最终用户</th><th>状态</th><th>创建</th><th></th></tr></thead><tbody>${project.sessions.map(s => `<tr><td><b>${esc(s.title || '会话 ' + String(s.id).slice(0, 6))}</b></td><td>${esc(s.end_user_id || '-')}</td><td>${statusBadge(s.state)}</td><td>${new Date(s.created_at).toLocaleString()}</td><td><button class="btn small" data-project-session="${esc(s.id)}">打开</button></td></tr>`).join('')}</tbody></table>` : empty('该项目还没有会话。')}</div>
    <div class="card"><h2>共享文件</h2><div class="small muted" style="margin-bottom:8px">项目级共享文件，作为只读上下文进入项目内每个会话的轮次。</div>
      <div class="row" style="margin-bottom:10px"><input class="input" id="project-file-name" placeholder="文件名" style="max-width:240px"><input type="file" id="project-file-input"><button class="btn primary" id="project-file-upload">上传</button></div>
      ${projectFiles.length ? `<table class="table"><thead><tr><th>文件</th><th>大小</th><th>更新</th></tr></thead><tbody>${projectFiles.map(f => `<tr><td class="mono">${esc(f.name)}${f.artifact ? ' <span class="tag">产物</span>' : ''}</td><td>${f.bytes}</td><td>${new Date(f.updated_at).toLocaleString()}</td></tr>`).join('')}</tbody></table>` : empty('还没有项目级共享文件。')}</div>
    <div class="card"><h2>会话工作文件</h2><div class="small muted" style="margin-bottom:8px">各会话持久化的工作区文件；跨 Turn 保留，工具会话复用运行环境。</div>${(project.workspace || []).length ? `<table class="table"><thead><tr><th>会话</th><th>文件</th><th>大小</th></tr></thead><tbody>${project.workspace.map(w => w.files.length ? w.files.map((f, i) => `<tr><td>${i === 0 ? esc(w.title || String(w.session_id).slice(0, 8)) : ''}</td><td class="mono">${esc(f.name)}${f.artifact ? ' <span class="tag">产物</span>' : ''}</td><td>${f.bytes}</td></tr>`).join('') : '').filter(Boolean).join('')}</tbody></table>` : empty('项目会话还没有持久文件。')}</div>`;
  $('#project-back').onclick = () => nav('services', project.deployment_id);
  $$('[data-project-session]').forEach(b => b.onclick = () => nav('sessions', b.dataset.projectSession));
  $('#project-file-upload').onclick = async () => {
    const fileInput = $('#project-file-input');
    const name = $('#project-file-name').value.trim() || (fileInput.files[0] ? fileInput.files[0].name : '');
    if (!name || !fileInput.files.length) return toast('请选择文件和文件名');
    if (fileInput.files[0].size > 8 * 1024 * 1024) return toast('文件超过 8MB');
    const raw = await fileInput.files[0].arrayBuffer();
    const b64 = btoa(String.fromCharCode(...new Uint8Array(raw)));
    try {
      await post(`/api/projects/${id}/files`, {name, content_b64: b64});
      toast('已上传项目共享文件');
      await renderProject(id);
    } catch (e) { toast(e.message); }
  };
}

async function renderCreateService() {
  setCrumb('创建 Runtime');
  const [opts, maps] = await Promise.all([loadRuntimeBindOptions(), loadAgentMaps()]);
  const agents = (maps.agents || []).filter(a => (a.state || 'ACTIVE') === 'ACTIVE');
  const modelOptions = opts.models.filter(m => m.state === 'ACTIVE' && m.model_kind !== 'embedding');
  const images = opts.images || [];
  view.innerHTML = `<div class="create-page">
    <div class="create-head"><button class="back" id="svc-cancel" title="返回 Runtime 列表" aria-label="返回 Runtime 列表">‹</button><h1>创建智能体运行时（Runtime）</h1></div>
    <div class="create-form"><form id="service-create-form">
      <section class="create-section"><h2 class="create-section-title">基础信息</h2>
        <div class="formgrid">
          <div class="field"><label for="svc-name">Runtime 名称</label><input class="input" id="svc-name" placeholder="例如：生产订单助手 Runtime"><div class="hint">名称创建后用于列表、会话与客户应用绑定；保持与实际后端服务的对应关系。</div></div>
          <div class="field"><label for="svc-mode">服务模式</label><select class="select" id="svc-mode"><option value="service">Agent as a Service</option><option value="session">Agent as a Session</option><option value="worker">Agent as a Worker</option></select><div class="hint">模式创建后固定；切换需新建 Runtime。</div></div>
          <div class="field"><label for="svc-source">逻辑来源</label><select class="select" id="svc-source"><option value="harness">已发布 Agent Harness 版本</option><option value="custom">自定义运行时镜像</option></select><div class="hint">Harness 版本固定不可变；自定义镜像仅显示已批准且可部署的镜像。</div></div>
        </div>
      </section>
      <section class="create-section"><h2 class="create-section-title">来源与发布版本</h2>
        <div id="svc-agent-fields"><div class="formgrid">
          <div class="field"><label for="svc-agent">智能体（Agent Harness）</label><select class="select" id="svc-agent"><option value="">请选择智能体</option>${agents.map(a => `<option value="${esc(a.id)}">${esc(a.name)}</option>`).join('')}</select></div>
          <div class="field"><label for="svc-publication">已发布版本</label><select class="select" id="svc-publication" disabled><option value="">先选择智能体</option></select><div class="hint">Runtime 创建的服务修订固定引用该不可变版本；已有会话继续保持原修订。</div></div>
        </div></div>
        <div id="svc-custom-fields" class="hidden"><div class="formgrid">
          <div class="field"><label for="svc-image">运行镜像</label><select class="select" id="svc-image"><option value="">请选择镜像版本</option>${images.map(v => `<option value="${esc(v.id)}">${esc(v.repository_name || v.namespace || '镜像')} · ${esc((v.digest || '').slice(0, 12))}</option>`).join('')}</select><div class="hint">只显示扫描通过、已批准且运行时可用的镜像。${opts.imageDeployEnabled ? '' : '目录镜像拉取通道尚未启用，当前仅 allowlist 镜像可用。'}</div></div>
        </div></div>
      </section>
      <section class="create-section"><h2 class="create-section-title">运行载体与接入</h2>
        <div class="formgrid">
          <div class="field"><label for="svc-runtime-kind">实际运行载体</label><select class="select" id="svc-runtime-kind"><option value="container">Container</option><option value="cube">Cube microVM</option><option value="vm">VM</option></select><div class="hint">运行载体在服务修订中固定；不同载体的网络与资源能力以当前平台支持为准。</div></div>
          <div class="field"><label>支持的接入协议</label><div class="row"><label class="chip"><input type="checkbox" id="svc-proto-http" checked> HTTP</label><label class="chip"><input type="checkbox" id="svc-proto-mcp"> MCP</label><label class="chip"><input type="checkbox" id="svc-proto-a2a"> A2A</label><label class="chip"><input type="checkbox" id="svc-proto-agui"> AG-UI</label></div><div class="hint">HTTP 提供会话/轮次入口；MCP 与 A2A 走对应 Endpoint 路径；至少保留 HTTP 以便在线测试。</div></div>
          <div class="field"><label for="svc-network">网络访问</label><select class="select" id="svc-network"><option value="public">公网 / 平台入口</option><option value="vpc">VPC 内网</option><option value="both">公网 + VPC</option></select></div>
          <div class="field hidden" id="svc-vpc-field"><label for="svc-vpc">VPC</label><select class="select" id="svc-vpc"><option value="">请选择 VPC</option>${(opts.vpcs || []).map(v => `<option value="${esc(v.id)}">${esc(v.name || v.id)} · ${esc(v.cidr || '')}</option>`).join('')}</select></div>
          <div class="field"><label for="svc-idle">空闲超时（秒）</label><input class="input" id="svc-idle" type="number" min="60" max="604800" placeholder="平台默认"></div>
          <div class="field"><label for="svc-max">最长运行（秒）</label><input class="input" id="svc-max" type="number" min="60" max="604800" placeholder="平台默认"></div>
          <div class="field"><label for="svc-cpu">CPU</label><input class="input" id="svc-cpu" placeholder="例如 1"></div>
          <div class="field"><label for="svc-mem">内存</label><input class="input" id="svc-mem" placeholder="例如 2Gi"></div>
          <div class="field"><label>会话亲和</label><label class="checkline"><input type="checkbox" id="svc-affinity"> Session 模式下轮次复用预热池/工作区（best-effort）</label></div>
        </div>
        <div class="create-note">HTTP / MCP / A2A / AG-UI 为平台入口协议；生命周期与 CPU/内存对 Container 运行生效，Cube microVM 与 VM 的限制以实际平台能力为准。</div>
      </section>
      <section class="create-section"><h2 class="create-section-title">模型与资源绑定</h2>
        <div class="formgrid">
          ${serviceModelField(modelOptions, null, true)}
          ${backupModelField(modelOptions)}
          ${memoryInstanceField(opts.instances)}
        </div>
        <div id="svc-bindings">${capabilityOverrideFields(opts, {})}</div>
        ${modelOptions.length ? '' : '<div class="notice warn" role="alert">模型网关没有 ACTIVE 连接，无法创建 Runtime；请先到“模型网关”创建并测试连接。</div>'}
      </section>
    </form></div>
    <div class="create-footer"><button type="button" class="btn" id="svc-cancel-footer">取消</button><button type="button" class="btn primary" id="svc-create" ${modelOptions.length ? '' : 'disabled'}>创建 Runtime</button></div>
  </div>`;
  const backToList = () => nav('services');
  $('#svc-cancel').onclick = backToList;
  $('#svc-cancel-footer').onclick = backToList;
  $('#service-create-form').onsubmit = event => event.preventDefault();
  bindOverrideToggle();
  bindServiceBindingSlots(opts, {});
  let publicationCaps = {};
  const loadPublications = async agentId => {
    const select = $('#svc-publication');
    select.disabled = !agentId;
    publicationCaps = {};
    if (!agentId) { select.innerHTML = '<option value="">先选择智能体</option>'; return; }
    const [pubsResp, versionsResp] = await Promise.all([
      get('/api/agents/' + agentId + '/publications').catch(() => ({items: []})),
      get('/api/agents/' + agentId + '/versions').catch(() => ({items: []}))
    ]);
    const versions = new Map((versionsResp.items || []).map(v => [v.id, v]));
    const items = (pubsResp.items || []).filter(p => p.state === 'ONLINE');
    for (const p of items) {
      const version = versions.get(p.version_id);
      publicationCaps[p.id] = version?.capabilities || {};
    }
    select.innerHTML = items.length
      ? items.map(p => `<option value="${esc(p.id)}">v${p.version_seq || '?'} · 已发布</option>`).join('')
      : '<option value="">该智能体还没有 ONLINE 发布版本</option>';
    select.onchange = () => {
      renderServiceBindings($('#svc-bindings'), opts, publicationCaps[select.value] || {});
    };
    select.onchange();
  };
  $('#svc-source').onchange = () => {
    const custom = $('#svc-source').value === 'custom';
    $('#svc-agent-fields').classList.toggle('hidden', custom);
    $('#svc-custom-fields').classList.toggle('hidden', !custom);
    const kind = $('#svc-runtime-kind');
    if (kind) { kind.value = custom ? 'container' : kind.value; kind.disabled = custom; }
    if (custom) renderServiceBindings($('#svc-bindings'), opts, {});
  };
  $('#svc-network').onchange = () => {
    $('#svc-vpc-field').classList.toggle('hidden', !['vpc','both'].includes($('#svc-network').value));
  };
  $('#svc-agent').onchange = () => loadPublications($('#svc-agent').value);
  if (window.__serviceAgent) {
    const pending = window.__serviceAgent;
    window.__serviceAgent = null;
    const pendingPublication = window.__servicePublication;
    window.__servicePublication = null;
    if ($('#svc-agent').querySelector(`option[value="${CSS.escape(pending)}"]`)) {
      $('#svc-agent').value = pending;
      await loadPublications(pending);
      if (pendingPublication) $('#svc-publication').value = pendingPublication;
    }
  }
  $('#svc-create').onclick = async () => {
    const source = $('#svc-source').value;
    const name = $('#svc-name').value.trim();
    const model = $('#service-model').value;
    if (!name) return toast('请输入 Runtime 名称');
    if (!source) return toast('请选择逻辑来源');
    if (source === 'harness' && (!$('#svc-agent').value || !$('#svc-publication').value)) return toast('请选择智能体与 ONLINE 发布版本');
    if (source === 'custom' && !$('#svc-image').value) return toast('请选择运行镜像');
    if (!model) return toast('请选择模型网关连接');
    if ($('#service-backup-model').value === model) return toast('备用模型不能与主模型相同');
    if (['vpc','both'].includes($('#svc-network').value) && !$('#svc-vpc').value) return toast('请选择 VPC');
    const runtime_config = {
      runtime_kind: $('#svc-runtime-kind').value,
      protocols: ['http','mcp','a2a','agui'].filter(p => $('#svc-proto-' + p)?.checked),
      primary_protocol: $('#svc-proto-http')?.checked ? 'http' : (['mcp','a2a','agui'].find(p => $('#svc-proto-' + p)?.checked) || 'http'),
      network_mode: $('#svc-network').value,
      network_config: ['vpc','both'].includes($('#svc-network').value)
        ? {vpc_id: $('#svc-vpc').value} : {},
      session_affinity: $('#svc-affinity').checked,
      lifecycle: {
        idle_seconds: $('#svc-idle').value ? Number($('#svc-idle').value) : null,
        max_seconds: $('#svc-max').value ? Number($('#svc-max').value) : null},
      resources: {
        ...($('#svc-cpu').value ? {cpu: $('#svc-cpu').value} : {}),
        ...($('#svc-mem').value ? {memory: $('#svc-mem').value} : {})}
    };
    const body = {source, name, service_mode: $('#svc-mode').value,
                  model_connection_id: model,
                  backup_model_connection_id: $('#service-backup-model').value || null,
                  memory_instance_id: $('#service-memory').value || null,
                  memory_policy: memoryPolicyFromForm(),
                  capability_bindings: capabilityBindingsFromForm(opts),
                  runtime_config};
    if (source === 'harness') {
      body.agent_id = $('#svc-agent').value;
      body.publication_id = $('#svc-publication').value;
    } else {
      const image = images.find(v => v.id === $('#svc-image').value);
      if (!image) return toast('请选择运行镜像');
      runtime_config.image_ref = registryHost() + '/' + image.namespace;
      runtime_config.image_digest = image.digest;
    }
    const button = $('#svc-create'); button.disabled = true; button.textContent = '创建中…';
    try {
      const created = await post('/api/services', body);
      toast('Runtime 已创建');
      nav('services', created.id);
    } catch (e) { toast(e.message); button.disabled = false; button.textContent = '创建 Runtime'; }
  };
}

async function renderServices() {
  setCrumb('智能体运行时');
  const [{agents, byId}, deployments, sessions] = await Promise.all([loadAgentMaps(), get('/api/deployments'), get('/api/sessions')]);
  const ds = (deployments.items || []).filter(d => d.state !== 'DELETED');
  const revsByDeployment = {};
  await Promise.all(ds.map(async d => {
    const revs = await get('/api/deployments/' + d.id + '/revisions').catch(() => ({items: []}));
    revsByDeployment[d.id] = (revs.items || [])[0] || null;
  }));
  const rows = ds.map(d => {
    const agent = byId[d.agent_id] || {};
    const rev = revsByDeployment[d.id] || {};
    const cfg = rev.runtime_config || {};
    const carrier = cfg.runtime_kind || agent.runtime_kind || 'container';
    const protocols = (cfg.protocols || [cfg.protocol || 'http']).map(protocolLabel);
    const source = rev.source_type === 'custom' ? '自定义镜像' : `Harness · v${rev.version_seq ?? '?'}`;
    return {d, agent, rev, carrier, protocols, source};
  });
  view.innerHTML = pageHead('智能体运行时（Runtime）', 'Runtime 对应产品侧智能体服务（Deployment）与不可变服务修订，为智能体提供隔离运行、稳定 Endpoint 和观测能力；实际运行载体明确为 Container、Cube microVM 或 VM。',
      '<button class="btn" id="runtime-refresh">刷新</button><button class="btn primary" id="create-service">创建 Runtime</button>') +
    `<div class="guide">
      <div class="guide-card"><b><span class="guide-num">01</span>构建并发布 Agent Harness</b><p>在 Agent Harness 中配置指令、模型与能力，保存不可变版本并发布；Runtime 固定引用一个已发布版本。</p></div>
      <div class="guide-card"><b><span class="guide-num">02</span>配置并发布 Runtime</b><p>选择运行载体、接入协议、模型与组件绑定，生成新的不可变服务修订并获得稳定调用入口。</p></div>
      <div class="guide-card"><b><span class="guide-num">03</span>运行治理与观测</b><p>从 Runtime 详情发起在线测试，查看会话、Workspace、产物、失败原因、用量和待审批策略。</p></div>
    </div>
    <div class="toolbar">
      <div class="toolbar-left">
        <input class="input" id="runtime-search" type="search" placeholder="搜索名称、ID、Harness 或来源" aria-label="搜索 Runtime">
        <select class="select" id="runtime-carrier-filter" aria-label="按运行载体筛选"><option value="">全部运行载体</option><option value="Container">Container</option><option value="Cube microVM">Cube microVM</option><option value="VM">VM</option></select>
        <select class="select" id="runtime-status-filter" aria-label="按状态筛选"><option value="">全部状态</option><option value="ACTIVE">ACTIVE</option><option value="OFFLINE">OFFLINE</option></select>
        <span class="small muted" id="runtime-count">共 ${rows.length} 个 Runtime</span>
      </div>
      <div class="toolbar-left">
        <button class="btn small" id="runtime-prev" disabled>上一页</button><span class="small" id="runtime-page">1 / 1</span><button class="btn small" id="runtime-next" disabled>下一页</button>
      </div>
    </div>
    <div class="table-wrap">${rows.length ? `<table class="table no-tools runtime-table"><thead><tr><th>名称 / ID</th><th>状态</th><th>运行载体</th><th>来源</th><th>服务模式</th><th>当前修订</th><th>调用入口 / 协议</th><th>活动会话</th><th>更新时间</th><th>操作</th></tr></thead><tbody id="runtime-rows">${rows.map(({d, agent, rev, carrier, protocols, source}) => {
      const activeSessions = (sessions.items || []).filter(s => s.deployment_id === d.id && s.state === 'ACTIVE').length;
      const name = esc(d.name || '-');
      const search = [d.name, d.id, agent.name, source, carrier, protocols.join(' ')].filter(Boolean).join(' ').toLowerCase();
      return `<tr data-runtime-row data-id="${esc(d.id)}" data-carrier="${esc(runtimeLabel(carrier))}" data-state="${esc(d.state)}" data-search="${esc(search)}">
        <td><div class="name-cell"><a class="link" data-service="${esc(d.id)}" href="#/services/${encodeURIComponent(d.id)}">${name}</a><span class="id">${esc(d.id)}</span></div></td>
        <td>${statusBadge(d.state)}</td>
        <td><span class="tag ${carrier === 'cube' ? 'orange' : carrier === 'vm' ? 'blue' : 'gray'}">${esc(runtimeLabel(carrier))}</span></td>
        <td><div class="runtime-source"><span>${esc(source)}</span><span class="small muted">${esc(agent.name || '智能体')}</span></div></td>
        <td>${esc(serviceModeLabel(d.service_mode))}</td>
        <td><span class="version">r${d.generation}</span></td>
        <td><div class="name-cell"><span class="mono">/v1/endpoints/${esc(d.id)}</span><span class="small muted">${esc(protocols.join(' / '))}</span></div></td>
        <td>${activeSessions}</td>
        <td>${new Date(d.updated_at || d.created_at).toLocaleString()}</td>
        <td><div class="runtime-actions"><button class="btn small" data-service="${esc(d.id)}">详情</button><button class="btn small primary" data-runtime-test="${esc(d.id)}">在线测试</button>${lifecycleActions('deployments', d)}</div></td></tr>`;
    }).join('')}</tbody></table><div class="filter-empty" id="runtime-filter-empty" style="display:none;margin:0;border:0;border-top:1px solid var(--line);border-radius:0">没有匹配的 Runtime，请调整搜索或筛选条件。</div>` : empty('还没有 Runtime。点击“创建 Runtime”，可从已发布 Harness 版本创建，也可以使用自定义运行时镜像。')}</div>`;
  const rowsEl = $$('#runtime-rows [data-runtime-row]');
  let page = 1;
  const pageSize = 10;
  const applyFilter = () => {
    const q = ($('#runtime-search').value || '').trim().toLowerCase();
    const carrier = $('#runtime-carrier-filter').value;
    const state = $('#runtime-status-filter').value;
    const filtered = rowsEl.filter(el => {
      const okSearch = !q || (el.dataset.search || '').includes(q);
      const okCarrier = !carrier || el.dataset.carrier === carrier;
      const okState = !state || el.dataset.state === state;
      return okSearch && okCarrier && okState;
    });
    const pages = Math.max(1, Math.ceil(filtered.length / pageSize));
    page = Math.min(page, pages);
    rowsEl.forEach(el => { el.style.display = 'none'; });
    filtered.slice((page - 1) * pageSize, page * pageSize).forEach(el => { el.style.display = ''; });
    const count = $('#runtime-count'); if (count) count.textContent = `匹配 ${filtered.length} / 共 ${rows.length} 个 Runtime`;
    const pageLabel = $('#runtime-page'); if (pageLabel) pageLabel.textContent = `${page} / ${pages}`;
    const prev = $('#runtime-prev'), next = $('#runtime-next');
    if (prev) prev.disabled = page <= 1;
    if (next) next.disabled = page >= pages;
    const emptyEl = $('#runtime-filter-empty');
    if (emptyEl) emptyEl.style.display = (rows.length && !filtered.length) ? '' : 'none';
  };
  $('#runtime-search').oninput = () => { page = 1; applyFilter(); };
  $('#runtime-carrier-filter').onchange = () => { page = 1; applyFilter(); };
  $('#runtime-status-filter').onchange = () => { page = 1; applyFilter(); };
  $('#runtime-prev').onclick = () => { if (page > 1) { page -= 1; applyFilter(); } };
  $('#runtime-next').onclick = () => { page += 1; applyFilter(); };
  applyFilter();
  $('#runtime-refresh').onclick = () => route();
  $('#create-service').onclick = () => nav('services', 'new');
  $$('[data-service]').forEach(b => b.onclick = (e) => { e.preventDefault(); nav('services', b.dataset.service); });
  $$('[data-runtime-test]').forEach(b => b.onclick = () => openRuntimeTest(b.dataset.runtimeTest));
  bindLifecycle(() => renderServices());
  bindNav();
}

function serviceModelField(models, selected = null, required = false) {
  const active = models.filter(model => model.state === 'ACTIVE' && model.model_kind !== 'embedding');
  const unavailable = selected && !active.some(model => model.id === selected);
  const options = active.map(model =>
    `<option value="${esc(model.id)}" ${model.id === selected ? 'selected' : ''}>${esc(model.name)} · ${esc(model.model)}</option>`
  ).join('');
  return `<div class="field"><label for="service-model">推理模型</label>
    <select class="select" id="service-model">
      ${required ? '<option value="">请选择模型网关连接</option>' : '<option value="">平台默认模型（历史兼容）</option>'}
      ${unavailable ? '<option value="' + esc(selected) + '" selected>当前连接不可用</option>' : ''}
      ${options}
    </select>${required && !active.length ? '<div class="hint">模型网关还没有 ACTIVE 连接，请先到“模型网关”创建。</div>' : ''}</div>`;
}

function backupModelField(models, selected = null) {
  const active = models.filter(model => model.state === 'ACTIVE' && model.model_kind !== 'embedding');
  return `<div class="field"><label for="service-backup-model">备用模型</label>
    <select class="select" id="service-backup-model"><option value="">无备用</option>
      ${active.map(model => `<option value="${esc(model.id)}" ${model.id === selected ? 'selected' : ''}>${esc(model.name)} · ${esc(model.model)}</option>`).join('')}
    </select><div class="hint">主模型调用失败时受控切换一次；流式调用不切换。</div></div>`;
}

function memoryInstanceField(instances, selected = null, policy = {}, preferDefault = true) {
  const chosen = selected || (preferDefault ? ((instances.find(item => item.is_default) || {}).id || '') : '');
  const available = instances.filter(item =>
    item.deployment_id == null || item.deployment_id === '' || item.id === chosen);
  return `<div class="field"><label for="service-memory">Memory 实例</label>
    <select class="select" id="service-memory"><option value="">不绑定实例</option>
    ${available.map(instance => `<option value="${esc(instance.id)}" ${instance.id === chosen ? 'selected' : ''}>${esc(instance.name)} · ${esc(instance.engine)}${instance.is_default ? ' · 默认' : ''}</option>`).join('')}
    </select><div class="hint">一个实例只能绑定一个服务；已绑定的实例不会出现在其它服务的选择里。如需新实例，请先在“记忆”模块创建。</div></div>
    <div class="field"><label for="service-memory-retention">保留天数覆盖</label>
    <input class="input" id="service-memory-retention" type="number" min="0" max="3650" value="${policy.retention_days ?? ''}" placeholder="留空=实例默认"></div>`;
}

function memoryPolicyFromForm() {
  const instance = $('#service-memory')?.value;
  if (!instance) return null;
  const raw = $('#service-memory-retention')?.value;
  return {namespace: 'service',
          retention_days: raw === '' || raw == null ? null : Number(raw)};
}

async function loadRuntimeBindOptions() {
  const [models, instances, options, mcp, sandbox, images, vpcs] = await Promise.all([
    get('/api/model-connections'), get('/api/memory-instances'),
    capabilityOptions(), get('/api/mcp/catalog').catch(() => ({items: []})),
    get('/api/sandbox-services/bindable').catch(() => ({items: []})),
    get('/api/images/deployable').catch(() => ({items: [], deploy_enabled: false})),
    get('/api/vpcs').catch(() => ({items: []}))
  ]);
  return {models: models.items || [], instances: instances.items || [],
          options, mcp: mcp.items || [], sandbox: sandbox.items || [],
          images: images.items || [], imageDeployEnabled: images.deploy_enabled === true,
          vpcs: vpcs.items || []};
}

function sandboxChoices(opts) {
  return [
    {id: 'builtin-code-v1', label: '内置 Code 工具', tool_version_ids: ['builtin-code-v1'], tools: ['code_run']},
    {id: 'builtin-browser-v1', label: '内置 Browser 工具', tool_version_ids: ['builtin-browser-v1'], tools: ['browser_open']},
    ...(opts.sandbox || []).flatMap(service =>
      (service.versions || []).filter(v => v.state === 'ACTIVE' && (v.tool_version_ids || []).length)
        .map(v => ({id: v.id, label: `${service.name} · v${v.seq}`,
                    tool_version_ids: v.tool_version_ids || [], tools: v.tools || []})))
  ];
}

let serviceBindingSeed = {};

function capabilityOverrideFields(opts, bindings = {}) {
  return `<fieldset class="runtime-bindings"><legend>本服务绑定</legend>
    <div class="small muted" style="margin-bottom:8px">这些是本次部署实际使用的资源；创建服务时默认带入智能体版本的绑定，之后由本服务独立维护。</div>
    <div class="field"><label>沙箱工具</label><div id="svc-sandbox-slots"></div><div class="row" style="margin-top:4px"><button type="button" class="btn small" id="svc-sandbox-add">添加槽位</button></div><div class="hint">每个槽位选择一个沙箱服务版本或内置工具；同一工具不能重复。</div></div>
    <div class="field"><label>MCP 服务与工具</label><div id="svc-mcp-slots"></div><div class="row" style="margin-top:4px"><button type="button" class="btn small" id="svc-mcp-add">添加 MCP 槽位</button></div><div class="hint">每个槽位选择一个 MCP 服务并勾选工具；最多 3 个服务。</div></div>
    <div class="field"><label>知识库</label><div id="svc-knowledge-slots"></div><div class="row" style="margin-top:4px"><button type="button" class="btn small" id="svc-knowledge-add">添加槽位</button></div><div class="hint">每个槽位选择一个知识库，自动快照其当前 ACTIVE 文档版本；同一知识库不能重复。</div></div>
    <div class="field"><label>技能版本</label><div id="svc-skill-slots"></div><div class="row" style="margin-top:4px"><button type="button" class="btn small" id="svc-skill-add">添加槽位</button></div><div class="hint">每个槽位选择一个技能版本；同一版本不能重复。</div></div>
  </fieldset>`;
}

function renderServiceBindings(target, opts, bindings = {}) {
  target.innerHTML = capabilityOverrideFields(opts, bindings);
  bindServiceBindingSlots(opts, bindings);
}

function bindServiceBindingSlots(opts, bindings = {}) {
  serviceBindingSeed = bindings || {};
  const choices = sandboxChoices(opts);
  const toolIds = new Set(bindings.tool_version_ids || []);
  let sandboxSlots = choices.filter(choice =>
    choice.tool_version_ids.some(id => toolIds.has(id))).map(choice => choice.id);
  if (!sandboxSlots.length) sandboxSlots = [''];
  const seedMcp = bindings.mcp_external || [];
  let mcpSlots = seedMcp.length
    ? seedMcp.map(b => ({server_id: b.server_id, tools: [...(b.tools || [])]}))
    : [{server_id: '', tools: []}];
  const knowledgeChoices = opts.options.knowledge_bases || [];
  const skillChoices = opts.options.skills || [];
  let knowledgeSlots = (bindings.knowledge_base_ids || [])
    .filter(id => knowledgeChoices.some(item => item.id === id));
  if (!knowledgeSlots.length && !(bindings.knowledge_base_ids || []).length) {
    const baseMap = opts.options.knowledge_base_by_version || {};
    knowledgeSlots = [...new Set((bindings.knowledge_version_ids || [])
      .map(vid => baseMap[vid]).filter(Boolean))]
      .filter(id => knowledgeChoices.some(item => item.id === id));
  }
  let skillSlots = (bindings.skill_version_ids || [])
    .filter(id => skillChoices.some(item => item.id === id));
  if (!knowledgeSlots.length) knowledgeSlots = [''];
  if (!skillSlots.length) skillSlots = [''];

  const renderSandbox = () => {
    const host = $('#svc-sandbox-slots'); if (!host) return;
    const used = index => {
      const names = new Set();
      sandboxSlots.forEach((id, i) => {
        if (i === index || !id) return;
        const choice = choices.find(c => c.id === id);
        (choice?.tools || []).forEach(name => names.add(name));
      });
      return names;
    };
    host.innerHTML = sandboxSlots.map((id, index) => {
      const blocked = used(index);
      const current = choices.find(c => c.id === id);
      const options = choices.filter(c => c.id === id ||
        !(c.tools || []).some(name => blocked.has(name)));
      return `<div class="row" style="gap:8px;align-items:center;margin-bottom:8px">
        <select class="select svc-sandbox-slot" data-index="${index}" style="flex:1;max-width:520px">
          <option value="">未启用</option>
          ${id && !current ? `<option value="${esc(id)}" selected>已下线或不可用</option>` : ''}
          ${options.map(c => `<option value="${esc(c.id)}" ${c.id === id ? 'selected' : ''}>${esc(c.label)} · ${esc((c.tools || []).join(','))}</option>`).join('')}
        </select>
        <button type="button" class="btn small" data-sandbox-remove="${index}" ${sandboxSlots.length === 1 ? 'disabled' : ''}>移除</button>
      </div>`;
    }).join('');
    $$('.svc-sandbox-slot', host).forEach(select => select.onchange = () => {
      sandboxSlots[Number(select.dataset.index)] = select.value;
      renderSandbox();
    });
    $$('[data-sandbox-remove]', host).forEach(button => button.onclick = () => {
      sandboxSlots.splice(Number(button.dataset.sandboxRemove), 1);
      if (!sandboxSlots.length) sandboxSlots = [''];
      renderSandbox();
    });
    const add = $('#svc-sandbox-add');
    if (add) add.disabled = sandboxSlots.length >= 4;
  };

  const renderMcp = () => {
    const host = $('#svc-mcp-slots'); if (!host) return;
    const usedServers = index => new Set(mcpSlots
      .filter((slot, i) => i !== index && slot.server_id)
      .map(slot => slot.server_id));
    host.innerHTML = mcpSlots.map((slot, index) => {
      const blocked = usedServers(index);
      const servers = (opts.mcp || []).filter(server =>
        server.id === slot.server_id || !blocked.has(server.id));
      const current = (opts.mcp || []).find(server => server.id === slot.server_id);
      const tools = (current?.tools || []).map(tool =>
        `<label class="chip"><input type="checkbox" class="svc-mcp-tool" data-index="${index}" value="${esc(tool.name)}" ${slot.tools.includes(tool.name) ? 'checked' : ''}> ${esc(tool.name)}</label>`).join('');
      return `<div class="card svc-mcp-slot" data-index="${index}" style="margin-bottom:8px;padding:10px">
        <div class="row" style="gap:8px;align-items:center">
          <select class="select svc-mcp-server" data-index="${index}" style="flex:1;max-width:360px">
            <option value="">选择 MCP 服务</option>
            ${servers.map(server => `<option value="${esc(server.id)}" ${server.id === slot.server_id ? 'selected' : ''}>${esc(server.name)}</option>`).join('')}
          </select>
          <button type="button" class="btn small" data-mcp-remove="${index}" ${mcpSlots.length === 1 ? 'disabled' : ''}>移除</button>
        </div>
        ${slot.server_id ? `<div class="row" style="margin-top:8px;gap:6px">${tools || '<span class="small muted">该服务没有可绑定工具</span>'}</div>` : ''}
      </div>`;
    }).join('');
    $$('.svc-mcp-server', host).forEach(select => select.onchange = () => {
      mcpSlots[Number(select.dataset.index)] = {server_id: select.value, tools: []};
      renderMcp();
    });
    $$('.svc-mcp-tool', host).forEach(box => box.onchange = () => {
      const slot = mcpSlots[Number(box.dataset.index)];
      if (box.checked && !slot.tools.includes(box.value)) slot.tools.push(box.value);
      if (!box.checked) slot.tools = slot.tools.filter(name => name !== box.value);
    });
    $$('[data-mcp-remove]', host).forEach(button => button.onclick = () => {
      mcpSlots.splice(Number(button.dataset.mcpRemove), 1);
      if (!mcpSlots.length) mcpSlots = [{server_id: '', tools: []}];
      renderMcp();
    });
    const add = $('#svc-mcp-add');
    if (add) add.disabled = mcpSlots.length >= 3 || mcpSlots.length >= (opts.mcp || []).length;
  };

  const renderVersionSlots = (hostId, slots, choices, addId, max) => {
    const host = $('#' + hostId); if (!host) return;
    const kind = hostId === 'svc-knowledge-slots' ? 'knowledge' : 'skill';
    host.innerHTML = slots.map((id, index) => {
      const used = new Set(slots.filter((_, i) => i !== index).filter(Boolean));
      const options = choices.filter(item => item.id === id || !used.has(item.id));
      return `<div class="row" style="gap:8px;align-items:center;margin-bottom:8px">
        <select class="select svc-version-slot svc-${kind}-slot" data-index="${index}" data-kind="${kind}" style="flex:1;max-width:520px">
          <option value="">未启用</option>
          ${id && !choices.some(item => item.id === id) ? '<option value="" selected>已删除或不可用</option>' : ''}
          ${options.map(item => `<option value="${esc(item.id)}" ${item.id === id ? 'selected' : ''}>${esc(item.label)}</option>`).join('')}
        </select>
        <button type="button" class="btn small" data-version-remove="${index}" data-kind="${kind}" ${slots.length === 1 ? 'disabled' : ''}>移除</button>
      </div>`;
    }).join('');
    $$('.svc-' + kind + '-slot', host).forEach(select => select.onchange = () => {
      const i = Number(select.dataset.index);
      if (kind === 'knowledge') knowledgeSlots[i] = select.value;
      else skillSlots[i] = select.value;
      renderVersionSlots(hostId, kind === 'knowledge' ? knowledgeSlots : skillSlots, choices, addId, max);
    });
    $$('[data-version-remove]', host).forEach(button => button.onclick = () => {
      if (button.dataset.kind !== kind) return;
      const i = Number(button.dataset.versionRemove);
      if (kind === 'knowledge') { knowledgeSlots.splice(i, 1); if (!knowledgeSlots.length) knowledgeSlots = ['']; }
      else { skillSlots.splice(i, 1); if (!skillSlots.length) skillSlots = ['']; }
      renderVersionSlots(hostId, kind === 'knowledge' ? knowledgeSlots : skillSlots, choices, addId, max);
    });
    const add = $('#' + addId);
    const slotsNow = kind === 'knowledge' ? knowledgeSlots : skillSlots;
    if (add) add.disabled = !choices.length || slotsNow.length >= Math.min(max, choices.length);
  };

  renderSandbox();
  renderMcp();
  renderVersionSlots('svc-knowledge-slots', knowledgeSlots, knowledgeChoices, 'svc-knowledge-add', 10);
  renderVersionSlots('svc-skill-slots', skillSlots, skillChoices, 'svc-skill-add', 20);
  $('#svc-sandbox-add')?.addEventListener('click', () => {
    if (sandboxSlots.length >= 4) return toast('最多 4 个沙箱槽位');
    sandboxSlots.push('');
    renderSandbox();
  });
  $('#svc-mcp-add')?.addEventListener('click', () => {
    if (mcpSlots.length >= 3) return toast('最多 3 个 MCP 槽位');
    mcpSlots.push({server_id: '', tools: []});
    renderMcp();
  });
  $('#svc-knowledge-add')?.addEventListener('click', () => {
    if (knowledgeSlots.length >= 10) return toast('最多 10 个知识库槽位');
    knowledgeSlots.push('');
    renderVersionSlots('svc-knowledge-slots', knowledgeSlots, knowledgeChoices, 'svc-knowledge-add', 10);
  });
  $('#svc-skill-add')?.addEventListener('click', () => {
    if (skillSlots.length >= 20) return toast('最多 20 个技能槽位');
    skillSlots.push('');
    renderVersionSlots('svc-skill-slots', skillSlots, skillChoices, 'svc-skill-add', 20);
  });
}

function capabilityBindingsFromForm(opts) {
  const choices = sandboxChoices(opts);
  const sandboxIds = $$('#svc-sandbox-slots .svc-sandbox-slot').map(select => select.value).filter(Boolean);
  const versions = choices.filter(choice => sandboxIds.includes(choice.id));
  const toolIds = [...new Set(versions.flatMap(version => version.tool_version_ids || []))];
  const tools = {code: false, browser: false};
  versions.forEach(version => (version.tools || []).forEach(tool => {
    if (tool === 'code_run') tools.code = true;
    if (tool === 'browser_open') tools.browser = true;
  }));
  const mcp = [];
  $$('#svc-mcp-slots .svc-mcp-slot').forEach((slotEl, index) => {
    const serverId = $('.svc-mcp-server', slotEl)?.value;
    if (!serverId) return;
    const selected = $$('.svc-mcp-tool', slotEl).filter(box => box.checked).map(box => box.value);
    if (!selected.length) return;
    const seed = (serviceBindingSeed.mcp_external || []).find(item => item.server_id === serverId) || {};
    const binding = {server_id: serverId, tools: selected};
    if (seed.catalog_sha256) binding.catalog_sha256 = seed.catalog_sha256;
    if (seed.tool_version_ids) binding.tool_version_ids = seed.tool_version_ids;
    mcp.push(binding);
  });
  return {
    mcp_external: mcp,
    tool_version_ids: toolIds,
    tools,
    knowledge_base_ids: [...new Set($$('#svc-knowledge-slots .svc-knowledge-slot')
      .map(select => select.value).filter(Boolean))],
    skill_version_ids: [...new Set($$('#svc-skill-slots .svc-skill-slot')
      .map(select => select.value).filter(Boolean))]
  };
}

function bindOverrideToggle() {
  if (!$('#svc-override')) return;
  $('#svc-override').onchange = () => {
    $('#svc-override-fields').classList.toggle('hidden', !$('#svc-override').checked);
  };
}

async function openRuntimeTest(deploymentId, deployment) {
  const d = deployment || await get('/api/deployments/' + deploymentId);
  const sessions = (await get('/api/sessions').catch(() => ({items: []}))).items || [];
  const active = sessions.filter(s => s.deployment_id === deploymentId && s.state === 'ACTIVE');
  modal('在线测试 · ' + d.name,
    `<p class="form-intro">从当前 Runtime 发起真实测试轮次。选择已有活动会话，或新建会话；会创建真实 Turn 并进入会话详情查看状态、失败原因、Workspace、产物和证据。</p>
    <div class="field"><label for="runtime-test-session">目标会话</label><select class="select" id="runtime-test-session"><option value="">新建测试会话</option>${active.map(s => `<option value="${esc(s.id)}">${esc(s.title || '会话 ' + s.id.slice(0,8))} · ${esc(s.id.slice(0,8))}</option>`).join('')}</select></div>
    <div class="field"><label for="runtime-test-input">测试输入</label><textarea class="textarea" id="runtime-test-input" placeholder="请输入要发送给 Runtime 的测试内容">请用一句话说明你可以处理什么。</textarea><div class="hint">测试通过当前生效修订和 Endpoint 所在服务运行；不会切换版本。</div></div>`,
    '<button class="btn primary" id="submit-runtime-test">发送测试</button>');
  $('#submit-runtime-test').onclick = async () => {
    const button = $('#submit-runtime-test');
    const input = ($('#runtime-test-input').value || '').trim();
    if (!input) return toast('请输入测试内容');
    const existing = $('#runtime-test-session').value;
    button.disabled = true; button.textContent = '提交中…';
    try {
      let sessionId = existing;
      if (!sessionId) {
        const route = d.service_mode === 'worker' ? 'worker-workspaces' : 'sessions';
        const created = await post(`/api/deployments/${deploymentId}/${route}`, {title: 'Runtime 在线测试'});
        sessionId = created.id;
      }
      await post(`/api/sessions/${sessionId}/turns`, {input});
      closeModal();
      toast('测试已提交');
      nav('sessions', sessionId);
    } catch (e) {
      toast(e.message);
      button.disabled = false; button.textContent = '发送测试';
    }
  };
}

async function renderService(id) {
  setCrumb('智能体运行时');
  const d = await get('/api/deployments/' + id);
  const [revisions, apps, sessions, publications, models, instances, admission, releasesResp, candidateResp, identityResp, projectsResp, usageResp] = await Promise.all([
    get('/api/deployments/' + id + '/revisions'),
    get('/api/applications'), get('/api/sessions'), get('/api/agents/' + d.agent_id + '/publications'), get('/api/model-connections'), get('/api/memory-instances'),
    get('/api/deployments/' + id + '/admission').catch(() => ({unavailable: true, policy: {}, metrics: null})),
    get('/api/deployments/' + id + '/releases').catch(() => ({items: [], unavailable: true})),
    get('/api/deployments/' + id + '/candidate').catch(() => ({candidate:null,unavailable:true})),
    get('/api/deployments/' + id + '/identity').catch(() => ({unavailable: true})),
    get('/api/deployments/' + id + '/projects').catch(() => ({items: []})),
    get('/api/usage/services').catch(() => ({items: []})),
  ]);
  const identity = identityResp.unavailable ? null : identityResp;
  const projects = projectsResp.items || [];
  const candidate = candidateResp.candidate || null;
  const releases = releasesResp.items || [];
  const usageRow = (usageResp.items || []).find(x => x.deployment_id === id) || {};
  const admissionUnavailable = admission.unavailable || !admission.policy;
  if (!admission.policy) admission.policy = {};
  const agent = await get('/api/agents/' + d.agent_id);
  const allVersions = await get('/api/agents/' + d.agent_id + '/versions').catch(() => ({items: []}));
  const activeVersion = (allVersions.items || []).find(v => v.id === d.active_version_id);
  const revs = revisions.items || [];
  const previousRevision = revs.filter(r => r.generation < d.generation).sort((a,b) => b.generation - a.generation)[0];
  const bound = [];
  await Promise.all((apps.items || []).map(async app => {
    const list = await get(`/api/applications/${app.id}/deployments`).catch(() => ({items: []}));
    if ((list.items || []).some(x => x.id === id)) bound.push(app);
  }));
  const serviceSessions = (sessions.items || []).filter(s => s.deployment_id === id);
  const activeSessions = serviceSessions.filter(s => s.state === 'ACTIVE');
  const pendingApprovals = [];
  await Promise.all(activeSessions.map(async s => {
    const resp = await get('/api/approvals?state=PENDING&session_id=' + encodeURIComponent(s.id)).catch(() => ({items: []}));
    for (const a of (resp.items || [])) pendingApprovals.push({...a, session_id: s.id, session_title: s.title || s.id.slice(0, 8)});
  }));
  const current = revs[0] || null;
  const serviceCaps = {...(activeVersion?.capabilities || {}), ...(current?.capability_bindings || {})};
  const runtimeCfg = current?.runtime_config || {};
  const currentModel = (models.items || []).find(m => m.id === current?.model_connection_id);
  const currentBackup = (models.items || []).find(m => m.id === current?.backup_model_connection_id);
  const currentMemory = (instances.items || []).find(m => m.id === current?.memory_instance_id);
  const carrierKind = runtimeCfg.runtime_kind || activeVersion?.runtime_kind || agent.runtime_kind || 'container';
  const carrier = runtimeLabel(carrierKind);
  const protocols = (runtimeCfg.protocols || [runtimeCfg.protocol || 'http']).map(protocolLabel);
  const endpoint = `/v1/endpoints/${id}`;
  const carrierClass = carrierKind === 'cube' ? 'orange' : carrierKind === 'vm' ? 'blue' : 'gray';

  const overviewNodes = [
    `<div class="stats"><div class="stat"><span>当前修订</span><b>r${d.generation}</b><small>绑定 v${current?.version_seq || '?'}</small></div>
      <div class="stat"><span>实际运行载体</span><b style="font-size:18px">${esc(carrier)}</b><small>${esc(serviceModeLabel(d.service_mode))}</small></div>
      <div class="stat"><span>调用入口</span><b class="mono" style="font-size:13px;line-height:1.5;word-break:break-all">${esc(endpoint)}</b><small>${esc(protocols.join(' / '))}</small></div>
      <div class="stat"><span>客户应用</span><b>${bound.length}</b><small>已绑定应用 · 活动会话 ${activeSessions.length}</small></div></div>`,
    `<div class="quick-call"><div><h3>快速调用与测试</h3><div class="kv"><span>Endpoint</span><a class="link mono" href="#/services/${encodeURIComponent(id)}">${esc(endpoint)}</a><button class="copy" id="runtime-copy-endpoint" type="button">复制</button></div><div class="kv" style="margin-top:6px"><span>接入协议</span><span>${esc(protocols.join(' / '))}</span></div></div><div class="kv"><span>凭据边界</span><b>客户应用凭据仅服务端持有</b><span class="small muted">从「客户接入」绑定应用并签发凭据</span></div><div class="row"><button class="btn primary" id="runtime-test-quick" type="button">在线测试</button><button class="btn" id="runtime-call-example" type="button">调用示例</button></div></div>`,
    `<div class="notice">调用入口由平台 Endpoint/网络策略提供；公网域名、私网接入、自定义域名、流量治理与 SLA 监控尚未启用。Runtime 底层记录为智能体服务（Deployment）与服务修订，创建后每次切换/回退都会写入新修订。</div>`,
    `<div class="card"><h2>版本与运行信息</h2><dl class="kv"><dt>服务模式</dt><dd>${esc(serviceModeLabel(d.service_mode))}</dd><dt>当前版本</dt><dd>${activeVersion ? 'v' + activeVersion.seq : '未知'} · 修订 r${d.generation}</dd><dt>接入方式</dt><dd>${esc(modeLabel(activeVersion?.mode || 'configured'))}</dd><dt>实际运行载体</dt><dd><span class="tag ${carrierClass}">${esc(carrier)}</span></dd>${activeVersion?.image_ref ? `<dt>镜像</dt><dd class="mono">${esc(activeVersion.image_ref)}</dd><dt>镜像 digest</dt><dd class="mono">${esc(activeVersion.image_digest || '-')}</dd>` : ''}<dt>服务修订</dt><dd>r${d.generation} · ${esc(current?.action || 'CREATE')}</dd><dt>创建 / 更新</dt><dd>${new Date(d.created_at).toLocaleString()} / ${new Date(d.updated_at).toLocaleString()}</dd></dl></div>`,
    `<div class="card"><div class="overview-card-title"><span>服务用量</span><button class="btn text" id="runtime-usage-link" type="button">查看全部用量与审计</button></div><div class="stats" style="margin:0"><div class="stat"><span>轮次</span><b>${usageRow.turns ?? 0}</b><small>本 Runtime 统计</small></div><div class="stat"><span>模型调用</span><b>${usageRow.model_calls ?? 0}</b><small>成功调用</small></div><div class="stat"><span>输入 Tokens</span><b>${usageRow.input_tokens ?? 0}</b><small>本 Runtime</small></div><div class="stat"><span>输出 Tokens</span><b>${usageRow.output_tokens ?? 0}</b><small>本 Runtime</small></div></div></div>`,
  ];

  const runtimeConfigNode = `<div class="card"><div class="overview-card-title"><span>运行配置</span><span class="small muted">实际生效修订 r${d.generation}</span></div>
       <div class="info-grid">
         <div class="field-block"><div class="field-label">实际运行载体</div><div class="field-value"><span class="tag ${carrierClass}">${esc(carrier)}</span></div></div>
         <div class="field-block"><div class="field-label">接入协议</div><div class="field-value">${esc(protocols.join(' + '))}</div></div>
         <div class="field-block"><div class="field-label">网络模式</div><div class="field-value">${esc(runtimeCfg.network_mode || 'public')}${(runtimeCfg.network_config || {}).vpc_id ? ' · ' + esc(runtimeCfg.network_config.vpc_id) : ''}</div></div>
         <div class="field-block"><div class="field-label">推理模型</div><div class="field-value">${esc(currentModel?.name || '平台默认（历史兼容）')}</div></div>
         <div class="field-block"><div class="field-label">备用模型</div><div class="field-value">${currentBackup ? esc(currentBackup.name) : '无备用'}</div></div>
         <div class="field-block"><div class="field-label">Memory 实例</div><div class="field-value">${esc(currentMemory?.name || '未绑定')} · ${esc(current?.memory_policy?.namespace === 'owner' ? '同 owner 共享' : '按服务隔离')}</div></div>
         <div class="field-block"><div class="field-label">沙箱工具</div><div class="field-value">${(serviceCaps.tool_version_ids || []).length} 个绑定版本</div></div>
         <div class="field-block"><div class="field-label">MCP / 知识 / 技能</div><div class="field-value">${(serviceCaps.mcp_external || []).length} 个 MCP 服务 · ${(serviceCaps.knowledge_base_ids || []).length ? `${(serviceCaps.knowledge_base_ids || []).length} 个知识库` : `${(serviceCaps.knowledge_version_ids || []).length} 个知识文档版本`} · ${(serviceCaps.skill_version_ids || []).length} 个技能版本</div></div>
         <div class="field-block"><div class="field-label">运行镜像</div><div class="field-value mono">${esc(runtimeCfg.image_ref || '平台运行时')}</div></div>
         <div class="field-block"><div class="field-label">生命周期 / 资源</div><div class="field-value">空闲 ${esc((runtimeCfg.lifecycle || {}).idle_seconds ?? '默认')}s · 最长 ${esc((runtimeCfg.lifecycle || {}).max_seconds ?? '默认')}s · CPU ${esc((runtimeCfg.resources || {}).cpu || '默认')} / 内存 ${esc((runtimeCfg.resources || {}).memory || '默认')}</div></div>
       </div>
       <div class="row" style="margin-top:14px"><button class="btn primary" data-edit-runtime type="button">修改运行配置</button><span class="small muted">模型、记忆与具体资源绑定都写入新修订；已有会话保持原修订。</span></div>
     </div>`;

  const sessionsNode = `<div class="card"><div class="row between"><h2>会话与运行</h2><div class="row"><button class="btn small primary" id="runtime-test-sessions" type="button">在线测试</button><button class="btn small" id="new-session-inline" type="button">新会话</button></div></div>
      <p class="small muted">从同一 Runtime 发起真实测试；进入会话可查看状态、失败原因、Workspace、产物与执行证据。</p>
      ${serviceSessions.length ? `<table class="table"><thead><tr><th>会话</th><th>范围</th><th>状态</th><th>创建</th><th>操作</th></tr></thead><tbody>${serviceSessions.slice().reverse().map(s => `<tr><td><b>${esc(s.title || '会话 ' + s.id.slice(0,6))}</b><div class="tiny muted mono">${esc(s.id)}</div></td><td>${s.application_id ? '客户应用 · ' + esc(s.end_user_id || '最终用户') : (s.debug ? '调试' : '开发者会话')}</td><td>${statusBadge(s.state)}</td><td>${new Date(s.created_at).toLocaleString()}</td><td><button class="btn small" data-session-open="${esc(s.id)}">打开会话 / 证据</button></td></tr>`).join('')}</tbody></table>` : empty('还没有会话。点击“在线测试”或“新会话”发起一次真实运行。')}
    </div>`;

  const approvalsNode = `<div class="card"><div class="row between"><h2>审批与策略</h2><span class="badge ${pendingApprovals.length ? 'warn' : 'gray'}">${pendingApprovals.length} 待处理</span></div>
      ${pendingApprovals.length ? pendingApprovals.map(a => {
        const policy = approvalPolicy(a);
        return `<div class="approval-card" data-approval-card="${esc(a.id)}">
          <div class="approval-head"><div><b>${esc(a.kind === 'loop' ? 'Loop 启动审批' : a.kind === 'tool' ? '工具调用审批' : a.kind || '审批')}</b><div class="small muted">会话 ${esc(a.session_title)} · Job ${esc(String(a.parent_job_id || '').slice(0, 8))}</div></div><span class="badge warn">待审批</span></div>
          <div class="policy-meta"><span class="tag gray">策略层：${esc(policy.layer)}</span><span class="tag gray">策略版本：${esc(policy.version)}</span></div>
          <div class="reason"><b>触发原因：</b>${esc(String(policy.reason).slice(0, 300))}</div>
          <div class="actions"><button class="btn small primary" data-resource-approve="${esc(a.id)}" type="button">批准</button><button class="btn small danger" data-resource-reject="${esc(a.id)}" type="button">拒绝</button><button class="btn small" data-open-approval-session="${esc(a.session_id)}" type="button">打开会话</button></div>
        </div>`;
      }).join('') : '<div class="small muted">当前 Runtime 的会话没有待处理审批。已生效策略与最近决策可在「策略与审批」查看。</div>'}
      <div class="small muted" style="margin-top:8px">批准或拒绝后会绑定回对应轮次；可在会话详情中查看最终状态、失败原因和历史证据。</div>
    </div>`;

  const identityNodes = [
    `<div class="card"><h2>Agent 身份</h2>
       ${identity ? `<div class="stats">
         <div class="stat"><span>身份 ID</span><b class="small mono" style="font-size:12px">${esc(identity.id)}</b><small>稳定身份</small></div>
         <div class="stat"><span>状态</span><b class="small" style="font-size:13px">${esc(identity.state)}</b><small>短时凭证绑定</small></div>
         <div class="stat"><span>模型</span><b>${identity.scopes?.model ? '✓' : '—'}</b><small>出口能力</small></div>
         <div class="stat"><span>工具</span><b>${identity.scopes?.mcp || 0} / ${identity.scopes?.sandbox || 0}</b><small>MCP / 沙箱</small></div>
         <div class="stat"><span>内容</span><b>${identity.scopes?.knowledge || 0} / ${identity.scopes?.skills || 0}</b><small>知识库 / 技能</small></div>
       </div><div class="row" style="margin-top:10px">${identity.state === 'ACTIVE' ? '<button class="btn danger" id="identity-disable" type="button">禁用身份</button>' : '<button class="btn primary" id="identity-restore" type="button">恢复身份</button>'}<span class="small muted">禁用后新签发的短时凭证立即失效；已有运行中任务按租约继续。</span></div>` : '<div class="notice warn">该服务创建于身份功能之前，尚无稳定 Agent 身份。<button class="btn small" id="identity-create" style="margin-left:8px" type="button">补建身份</button></div>'}
     </div>`,
  ];
  if (d.service_mode === 'session') {
    identityNodes.push(`<div class="card"><h2>项目</h2><div class="small muted" style="margin-bottom:8px">Session 模式服务以项目分组会话；同一项目、同一最终用户的长期记忆共享。</div>${projects.length ? `<table class="table"><thead><tr><th>项目</th><th>外部引用</th><th>状态</th><th>创建</th><th></th></tr></thead><tbody>${projects.map(p => `<tr><td><b>${esc(p.name)}</b><div class="tiny muted mono">${esc(p.id)}</div></td><td>${esc(p.external_ref || '-')}</td><td>${statusBadge(p.state)}</td><td>${new Date(p.created_at).toLocaleString()}</td><td><button class="btn small" data-project-open="${esc(p.id)}" type="button">打开</button></td></tr>`).join('')}</tbody></table>` : empty('还没有项目。')}<div class="row" style="margin-top:10px"><input class="input" id="project-name" placeholder="项目名称" style="max-width:240px"><button class="btn primary" id="project-create" type="button">创建项目</button></div></div>`);
  }

  const releaseNodes = [
    `<div class="grid g2"><div class="card"><h2>修订与回滚</h2>${revs.length ? `<table class="table"><thead><tr><th>修订</th><th>版本</th><th>动作</th><th>时间</th><th></th></tr></thead><tbody>${revs.map(r => `<tr><td><span class="version">r${r.generation}</span>${r.generation===d.generation?' <span class="badge ok">当前</span>':''}</td><td>v${r.version_seq || '?'}</td><td>${esc(r.action)}</td><td>${new Date(r.created_at).toLocaleString()}</td><td>${r.generation!==d.generation?`<button class="btn small" data-rollback="${r.publication_id}" data-gen="${r.generation}">${r.id === previousRevision?.id ? '回退上一版' : '发布此版本'}</button>`:''}</td></tr>`).join('')}</tbody></table>` : empty('暂无修订历史。')}</div>
      <div class="card"><h2>调用入口</h2><div class="call-grid"><div class="call-card"><b>HTTP 会话与轮次</b><code>POST /v1/endpoints/${esc(id)}/sessions</code><div class="small muted" style="margin-top:6px">Authorization + 签名头；凭据仅放客户后端</div></div><div class="call-card"><b>MCP / A2A</b><code>/v1/endpoints/${esc(id)}/mcp · /v1/endpoints/${esc(id)}/a2a</code><div class="small muted" style="margin-top:6px">按当前修订启用的接入协议提供</div></div></div><div class="row" style="margin-top:10px"><span class="small muted">当前支持协议：</span>${protocols.map(p => `<span class="tag gray">${esc(p)}</span>`).join('')}</div><div class="divider"></div><dl class="kv"><dt>当前版本</dt><dd>v${current?.version_seq || '?'} · r${d.generation}</dd><dt>客户应用</dt><dd>${bound.map(a => `<button class="btn small" data-bound-app="${esc(a.id)}">${esc(a.name)}</button>`).join(' ') || '未绑定'}</dd><dt>活动会话</dt><dd>${activeSessions.length}</dd></dl></div></div>`,
    `<div class="card"><h2>发布记录</h2><div class="small muted">每次切换或回退先生成发布工单，再写入不可变修订；失败的工单保留原因。</div>${releasesResp.unavailable ? '<div class="notice warn" role="alert">发布记录读取失败，请刷新重试。</div>' : releases.length ? `<table class="table" style="margin-top:12px"><thead><tr><th>状态</th><th>动作</th><th>目标版本</th><th>修订</th><th>说明</th><th>时间</th></tr></thead><tbody>${releases.map(t => `<tr><td>${statusBadge(t.state)}</td><td>${esc(t.action)}</td><td>v${t.target_version_seq ?? '?'}</td><td>${t.revision_generation ? 'r' + t.revision_generation : '-'}</td><td>${esc(t.error || t.reason || '-')}${t.state==='RUNNING'?` <button class="btn small" data-cancel-release="${esc(t.id)}">取消发布</button>`:''}</td><td>${new Date(t.created_at).toLocaleString()}</td></tr>`).join('')}</tbody></table>` : '<div class="small muted" style="margin-top:8px">还没有发布工单。</div>'}</div>`,
  ];

  const candidateNode = `<div class="card"><h2>候选版本与线上版本</h2><div class="notice">候选在独立环境调试，不复用线上会话、文件、长期记忆、MCP 或客户应用授权。测试模型不会随发布进入线上；生产模型与 Memory 沿用当前绑定。</div>
       <dl class="kv" style="margin-top:14px"><dt>线上版本</dt><dd>v${current?.version_seq || '?'} · r${d.generation}（只读）</dd><dt>候选</dt><dd>${candidate ? esc('来源 '+candidate.source_version_id+' · c'+candidate.revision) : '尚未设置'}</dd></dl>
       ${candidateResp.unavailable ? '<div class="notice warn">候选服务读取失败，请刷新重试。</div>' : `<fieldset class="formgrid" ${d.state!=='ACTIVE'?'disabled':''}><div class="field"><label>候选来源版本</label><select class="select" id="candidate-version">${(allVersions.items || []).filter(v=>!v.debug).map(v=>`<option value="${esc(v.id)}" ${v.id===candidate?.source_version_id?'selected':''}>v${v.seq} · ${esc(v.mode)}</option>`).join('')}</select></div><div class="field"><label>独立测试模型连接</label><select class="select" id="candidate-model"><option value="">请选择独立测试连接</option>${(models.items || []).filter(m=>m.state==='ACTIVE' && m.id!==current?.model_connection_id).map(m=>`<option value="${esc(m.id)}" ${m.id===candidate?.model_connection_id?'selected':''}>${esc(m.name)}</option>`).join('')}</select></div><div class="row"><button class="btn" id="candidate-save">保存候选</button><button class="btn" id="candidate-debug" ${!candidate?'disabled':''}>隔离调试</button><button class="btn primary" id="candidate-promote" ${!candidate?'disabled':''}>校验并发布候选</button></div></fieldset>`}
     </div>`;

  const runtimeNodes = [
    `<div class="card"><h2>运行实例</h2><div class="small muted">运行实例按执行创建、完成后回收；展示当前 Runtime 的排队、运行中及待释放实例，运行期间自动刷新。</div><div id="runtime-instances-box" style="margin-top:12px"><div class="small muted">加载中…</div></div><div id="worker-jobs-box" class="hidden" style="margin-top:12px"></div></div>`,
  ];

  const admissionNode = `<div class="card"><h2>伸缩与准入</h2>
       ${admissionUnavailable ? '<div class="notice warn" role="alert">准入策略读取失败，当前状态未知，暂不可编辑。请刷新重试。</div>' : ''}
       <p class="small muted">只限制在途轮次和等待队列；不启用自动扩缩。策略默认关闭，关闭时保持原有行为。</p>
       <fieldset class="formgrid" ${admissionUnavailable ? 'disabled' : ''}>
         <div class="field"><label>启用准入</label><select class="select" id="adm-enabled"><option value="false" ${admission.policy.enabled?'':'selected'}>关闭</option><option value="true" ${admission.policy.enabled?'selected':''}>启用</option></select></div>
         <div class="field"><label>服务在途上限</label><input class="input" id="adm-max" type="number" min="1" max="10000" value="${esc(admission.policy.max_inflight ?? 4)}"></div>
         <div class="field"><label>每最终用户在途上限</label><input class="input" id="adm-user" type="number" min="1" max="10000" value="${esc(admission.policy.max_inflight_per_end_user ?? 1)}"></div>
         <div class="field"><label>等待队列上限</label><input class="input" id="adm-queue" type="number" min="0" max="100000" value="${esc(admission.policy.queue_limit ?? 16)}"></div>
         <div class="field"><label>等待超时（秒）</label><input class="input" id="adm-timeout" type="number" min="1" max="86400" value="${esc(admission.policy.queue_timeout_seconds ?? 120)}"></div>
         <div class="field"><label>&nbsp;</label><button class="btn primary" id="adm-save">保存策略（r${esc(admission.policy.revision ?? 0)}）</button></div>
       </fieldset>
       <div class="small muted" style="margin-top:8px">平台租户上限：${esc(admission.policy.tenant_max_inflight ?? 64)} 在途；策略关闭或未配置时不拦截。平台全局开关关闭时策略不生效。</div>
       ${admission.metrics ? `<div class="divider"></div><div class="stats" style="margin:10px 0">
         <div class="stat"><span>已准入</span><b>${admission.metrics.counts.admitted}</b><small>占服务在途</small></div>
         <div class="stat"><span>等待准入</span><b>${admission.metrics.counts.waiting}</b><small>持久队列</small></div>
         <div class="stat"><span>执行中</span><b>${admission.metrics.counts.executing}</b><small>运行任务</small></div>
         <div class="stat"><span>释放中</span><b>${admission.metrics.counts.release_pending}</b><small>资源待回收</small></div>
       </div><div class="small muted">等待 p50/p95：${admission.metrics.admission_wait.p50_ms == null ? '无样本' : admission.metrics.admission_wait.p50_ms + ' / ' + admission.metrics.admission_wait.p95_ms + ' ms'}（样本 ${admission.metrics.admission_wait.samples}，窗口 ${admission.metrics.admission_wait.window_seconds}s）；启动 p50/p95：${admission.metrics.runtime_startup.p50_ms == null ? '无样本' : admission.metrics.runtime_startup.p50_ms + ' / ' + admission.metrics.runtime_startup.p95_ms + ' ms'}（样本 ${admission.metrics.runtime_startup.samples}）；池命中：${admission.metrics.pool_hit.rate == null ? '无样本' : Math.round(admission.metrics.pool_hit.rate*100) + '%'}（样本 ${admission.metrics.pool_hit.samples}）；活跃会话 15 分钟：${admission.metrics.sessions.active} / 打开 ${admission.metrics.sessions.open}</div>` : ''}
     </div>`;

  const nodeOrder = [...overviewNodes, runtimeConfigNode, sessionsNode, approvalsNode, ...identityNodes, ...releaseNodes, candidateNode, ...runtimeNodes, admissionNode];
  const idx = (arr, start) => arr.map((_, i) => start + i);
  let cursor = 0;
  const overviewIdx = idx(overviewNodes, cursor); cursor += overviewNodes.length;
  const runtimeCfgIdx = [cursor++];
  const sessionsIdx = [cursor++];
  const approvalsIdx = [cursor++];
  const identityIdx = idx(identityNodes, cursor); cursor += identityNodes.length;
  const releaseIdx = idx(releaseNodes, cursor); cursor += releaseNodes.length;
  const candidateIdx = [cursor++];
  const runtimeIdx = idx(runtimeNodes, cursor); cursor += runtimeNodes.length;
  const admissionIdx = [cursor++];
  view.innerHTML = `<div class="pagehead detail-head">
    <div class="detail-title"><button class="back" id="back-services" title="返回 Runtime 列表" aria-label="返回 Runtime 列表">‹</button>
      <div class="detail-title-wrap"><h1>${esc(d.name)}</h1>
        <div class="detail-sub">${statusBadge(d.state)}<span class="version">r${d.generation}</span><span class="tag ${carrierClass}">${esc(carrier)}</span><span>${esc(serviceModeLabel(d.service_mode))}</span><span class="mono">${esc(endpoint)}</span></div>
      </div>
    </div>
    <div class="actions"><button class="btn primary" id="runtime-test" type="button">在线测试</button><button class="btn" id="new-session" type="button">新会话</button><button class="btn" id="edit-runtime" type="button">修改运行配置</button><button class="btn" id="switch" type="button">切换版本或模型</button><button class="btn" id="service-access" type="button">客户接入</button><button class="btn" id="service-agent" type="button">智能体版本</button>${lifecycleActions('deployments', d)}</div>
  </div>${nodeOrder.join('')}`;

  $('#service-agent').onclick = () => nav('agents', d.agent_id);
  $('#service-access').onclick = () => nav('apps', '', {service: id});
  $$('[data-bound-app]').forEach(b => b.onclick = () => nav('apps', b.dataset.boundApp, {service: id}));
  $('#new-session').disabled = d.state !== 'ACTIVE';
  $('#switch').disabled = d.state !== 'ACTIVE';
  bindLifecycle((kind, resource, action) => action === 'delete' ? nav('services') : renderService(id));
  $('#back-services').onclick = () => nav('services');
  $('#runtime-test').onclick = () => openRuntimeTest(id, d);
  if ($('#runtime-test-quick')) $('#runtime-test-quick').onclick = () => openRuntimeTest(id, d);
  if ($('#runtime-test-sessions')) $('#runtime-test-sessions').onclick = () => openRuntimeTest(id, d);
  if ($('#runtime-copy-endpoint')) $('#runtime-copy-endpoint').onclick = async () => {
    try { await navigator.clipboard.writeText(endpoint); toast('Endpoint 已复制'); }
    catch (e) { toast('复制失败，请手动选择 Endpoint'); }
  };
  if ($('#runtime-call-example')) $('#runtime-call-example').onclick = () => modal('调用示例',
    `<p class="form-intro">使用客户应用凭据调用当前 Runtime 的 HTTP 入口。凭据只放客户后端，浏览器不保存。</p><pre class="codebox">POST ${location.origin}/v1/endpoints/${esc(id)}/sessions
Authorization: Bearer &lt;应用凭据&gt;
X-AgentOne-End-User: &lt;最终用户&gt;
X-AgentOne-Timestamp: &lt;Unix 秒&gt;
X-AgentOne-Signature: &lt;请求签名&gt;</pre>`);
  if ($('#runtime-usage-link')) $('#runtime-usage-link').onclick = () => nav('usage');
  $$('[data-open-approval-session]').forEach(b => b.onclick = () => nav('sessions', b.dataset.openApprovalSession));
  $$('[data-session-open]').forEach(b => b.onclick = () => nav('sessions', b.dataset.sessionOpen));
  $$('[data-resource-approve],[data-resource-reject]').forEach(b => b.onclick = async () => {
    const action = b.dataset.resourceApprove ? 'approve' : 'reject';
    const approvalId = b.dataset.resourceApprove || b.dataset.resourceReject;
    b.disabled = true;
    try {
      await post(`/api/approvals/${approvalId}/decide`, {action});
      toast(action === 'approve' ? '审批已通过' : '审批已拒绝');
      await renderService(id);
    } catch (e) { toast(e.message); b.disabled = false; }
  });
  $$('[data-project-open]').forEach(b => b.onclick = () => nav('projects', b.dataset.projectOpen));
  if ($('#project-create')) $('#project-create').onclick = async () => {
    const name = $('#project-name').value.trim();
    if (!name) return toast('请输入项目名称');
    try { await post(`/api/deployments/${id}/projects`, {name}); toast('项目已创建'); await renderService(id); }
    catch (e) { toast(e.message); }
  };
  const createSession = async () => {
    if (d.state !== 'ACTIVE') return toast('Runtime 当前不可用');
    try {
      if (d.service_mode === 'session') {
        modal('新建会话', `<div class="field"><label for="new-session-title">标题</label><input class="input" id="new-session-title" value="服务会话"></div><div class="field"><label for="new-session-project">项目</label><select class="select" id="new-session-project"><option value="">不指定项目</option>${projects.map(p => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join('')}</select></div>`, '<button class="btn primary" id="do-new-session">创建</button>');
        $('#do-new-session').onclick = async () => {
          try { const s = await post(`/api/deployments/${id}/sessions`, {title: $('#new-session-title').value || '服务会话', project_id: $('#new-session-project').value || null}); closeModal(); nav('sessions', s.id); }
          catch (e) { toast(e.message); }
        };
        return;
      }
      const workspaceRoute = d.service_mode === 'worker' ? 'worker-workspaces' : 'sessions';
      const s = await post(`/api/deployments/${id}/${workspaceRoute}`, {title: d.service_mode === 'worker' ? 'Worker 任务' : '服务会话'}); nav('sessions', s.id);
    } catch (e) { toast(e.message); }
  };
  $('#new-session').onclick = createSession;
  if ($('#new-session-inline')) $('#new-session-inline').onclick = createSession;
  $('#adm-save').onclick = async () => {
    try {
      await post(`/api/deployments/${id}/admission`, {
        expected_revision: admission.policy.revision ?? 0,
        enabled: $('#adm-enabled').value === 'true',
        max_inflight: Number($('#adm-max').value),
        max_inflight_per_end_user: Number($('#adm-user').value),
        queue_limit: Number($('#adm-queue').value),
        queue_timeout_seconds: Number($('#adm-timeout').value)});
      toast('准入策略已保存');
      await renderService(id);
    } catch (e) { toast(e.message); }
  };
  const loadRuntimeInstances = async () => {
    const box = $('#runtime-instances-box');
    if (!box) return;
    try {
      const resp = await get(`/api/deployments/${id}/runtime-instances`);
      const items = resp.items || [];
      box.innerHTML = items.length ? `<table class="table no-tools"><thead><tr><th>状态</th><th>类型</th><th>Job</th><th>会话</th><th>运行实例 / Ref</th><th>运行/释放</th><th>开始 / 更新</th></tr></thead><tbody>${items.map(j => `<tr><td>${statusBadge(j.state)}</td><td>${esc(j.kind || '-')}</td><td class="mono small">${esc(String(j.id || '').slice(0, 8))}</td><td>${j.session_id ? `<button class="btn small text" data-runtime-session="${esc(j.session_id)}">${esc(j.session_title || String(j.session_id).slice(0, 8))}</button>` : '-'}</td><td class="mono small">${esc(j.runtime_ref || '-')}</td><td class="small">${esc(j.runtime_state || '-')} / ${esc(j.release_state || '-')}</td><td class="small">${esc(new Date(j.created_at).toLocaleString())}<br><span class="muted">${j.updated_at ? esc(new Date(j.updated_at).toLocaleString()) : ''}</span></td></tr>`).join('')}</tbody></table>` : '<div class="small muted">当前没有排队中、运行中或待释放的运行实例。</div>';
      $$('[data-runtime-session]', box).forEach(b => b.onclick = () => nav('sessions', b.dataset.runtimeSession));
    } catch (e) {
      box.innerHTML = `<div class="notice warn">运行实例读取失败：${esc(e.message)}</div>`;
    }
  };
  loadRuntimeInstances();
  if (runtimeInstancePoll) clearInterval(runtimeInstancePoll);
  runtimeInstancePoll = setInterval(loadRuntimeInstances, 3000);
  if (d.service_mode === 'worker') {
    const box = $('#worker-jobs-box');
    if (box) {
      box.classList.remove('hidden');
      get(`/api/deployments/${id}/worker-jobs`).then(resp => {
        const jobs = resp.items || [];
        box.innerHTML = `<h3 style="margin-top:8px">Worker 任务队列</h3>${jobs.length ? `<table class="table"><thead><tr><th>轮次</th><th>输入</th><th>状态</th><th>Job</th><th>创建</th><th>错误</th></tr></thead><tbody>${jobs.map(j => `<tr><td>#${j.seq}</td><td>${esc(String(j.input || '').slice(0, 40))}</td><td>${statusBadge(j.state)}</td><td class="mono">${esc(String(j.job_id || '').slice(0, 8))}</td><td>${new Date(j.created_at).toLocaleString()}</td><td class="small muted">${esc((j.error || '').slice(0, 60))}</td></tr>`).join('')}</tbody></table>` : empty('还没有 Worker 任务。')}`;
      }).catch(() => {});
    }
  }
  detailTabs([
    {label: '概览', indexes: overviewIdx},
    {label: '运行配置', indexes: runtimeCfgIdx},
    {label: '会话与运行', indexes: sessionsIdx},
    {label: '审批与策略', indexes: approvalsIdx},
    {label: 'Agent 身份', indexes: identityIdx},
    {label: '修订与入口', indexes: releaseIdx.slice(0, 1)},
    {label: '发布记录', indexes: releaseIdx.slice(1, 2)},
    {label: '候选版本', indexes: candidateIdx},
    {label: '运行实例', indexes: runtimeIdx},
    {label: '伸缩与准入', indexes: admissionIdx},
  ]);
  const reviewRelease = async (body, commit) => {
    try {
      const report = await post(`/api/deployments/${id}/validate`, body);
      modal('发布校验与配置差异', `<div class="notice ${report.allowed?'ok':'warn'}">${report.allowed?'校验通过；确认后全量切换，新会话使用新版本。':'发布被阻断，请处理后重试。'}</div><div class="list">${(report.checks||[]).map(c=>`<div class="listrow"><div>${esc(c.message)}</div>${statusBadge(c.state)}</div>`).join('')}</div><h3 style="margin-top:16px">配置差异</h3>${report.diff?.length?`<table class="table release-diff"><thead><tr><th>字段</th><th>当前</th><th>目标</th></tr></thead><tbody>${report.diff.map(x=>`<tr><td>${esc(x.field)}</td><td class="mono">${esc(JSON.stringify(x.before))}</td><td class="mono">${esc(JSON.stringify(x.after))}</td></tr>`).join('')}</tbody></table>`:empty('配置没有差异。')}`, report.allowed?'<button class="btn primary" id="confirm-release">确认发布</button>':'');
      const button=$('#confirm-release');
      if(button) button.onclick=async()=>{button.disabled=true;try{await commit(report.generation);closeModal();toast('服务修订已写入');nav('services',id);}catch(e){button.disabled=false;toast(e.message);}};
    } catch(e) {toast(e.message);}
  };
  const switchTo = async (pub, gen, modelConnection, memoryInstance, memoryPolicy) => {
    const reason = prompt('发布说明（可选）', gen ? `发布历史修订 r${gen}` : '发布新版本');
    if (reason === null) return;
    const body={publication_id:pub,model_connection_id:modelConnection,
                memory_instance_id:memoryInstance,
                memory_policy: memoryInstance ? (memoryPolicy || null) : null};
    await reviewRelease(body,generation=>post(`/api/deployments/${id}`,{...body,action:'switch',reason,expected_generation:generation}));
  };
  $$('[data-cancel-release]').forEach(b=>b.onclick=async()=>{try{await post(`/api/releases/${b.dataset.cancelRelease}/cancel`,{});toast('未切换的发布已取消');await renderService(id);}catch(e){toast(e.message);}});
  if($('#candidate-save')) $('#candidate-save').onclick=async()=>{try{await post(`/api/deployments/${id}/candidate`,{source_version_id:$('#candidate-version').value,model_connection_id:$('#candidate-model').value,expected_revision:candidate?.revision||0});toast('候选已保存，线上未改变');await renderService(id);}catch(e){toast(e.message);}};
  if($('#candidate-debug')) $('#candidate-debug').onclick=async()=>{try{const result=await post(`/api/deployments/${id}/candidate/debug`,{});nav('sessions',result.session_id);}catch(e){toast(e.message);}};
  if($('#candidate-promote')) $('#candidate-promote').onclick=()=>reviewRelease({version_id:candidate.source_version_id},generation=>post(`/api/deployments/${id}/candidate/promote`,{expected_revision:candidate.revision,expected_generation:generation}));
  $$('[data-rollback]').forEach(b => {
    const needsRollbackApi = Number(b.dataset.gen) === previousRevision?.generation;
    b.disabled = d.state !== 'ACTIVE' || (needsRollbackApi && releasesResp.unavailable);
    if (d.state !== 'ACTIVE') b.title = '请先恢复服务';
    else if (b.disabled) b.title = '发布工单服务不可用，暂不能执行严格回退';
  });
  $$('[data-rollback]').forEach(b => b.onclick = () => {
    const revision = revs.find(r => r.generation === Number(b.dataset.gen));
    if (!revision) return;
    if (revision.id !== previousRevision?.id) {
      switchTo(revision.publication_id, revision.generation, revision.model_connection_id ?? null, revision.memory_instance_id ?? null, revision.memory_policy || {});
      return;
    }
    const reason = prompt('回退说明（可选）：恢复上一修订的版本、模型和 Memory 绑定；不恢复组件数据。', `回退到 r${revision.generation}`);
    if (reason === null) return;
    post(`/api/deployments/${id}/rollback`, {reason,expected_generation:d.generation})
      .then(() => { toast('回退修订已写入'); nav('services', id); })
      .catch(e => toast(e.message));
  });
  if ($('#identity-create')) $('#identity-create').onclick = async () => {
    try { await post(`/api/deployments/${id}/identity`, {}); toast('已补建 Agent 身份'); await renderService(id); }
    catch (e) { toast(e.message); }
  };
  if ($('#identity-disable')) $('#identity-disable').onclick = async () => {
    try { await post(`/api/deployments/${id}/identity/lifecycle`, {action: 'disable'}); toast('身份已禁用'); await renderService(id); }
    catch (e) { toast(e.message); }
  };
  if ($('#identity-restore')) $('#identity-restore').onclick = async () => {
    try { await post(`/api/deployments/${id}/identity/lifecycle`, {action: 'restore'}); toast('身份已恢复'); await renderService(id); }
    catch (e) { toast(e.message); }
  };
  const openEditRuntime = async () => {
    const opts = await loadRuntimeBindOptions();
    const currentPubId = current?.publication_id || d.publication_id;
    const onlinePubs = (publications.items || []).filter(p => p.state === 'ONLINE');
    const pubGroups = new Map();
    for (const p of onlinePubs) {
      const list = pubGroups.get(p.version_seq) || [];
      list.push(p); pubGroups.set(p.version_seq, list);
    }
    const pubOptions = [...pubGroups.entries()].sort((a, b) => a[0] - b[0]).map(([seq, list]) => {
      const selected = list.find(p => p.id === currentPubId) || list[list.length - 1];
      return `<option value="${esc(selected.id)}" ${selected.id === currentPubId ? 'selected' : ''}>v${seq} · 已发布${list.length > 1 ? ` (${list.length} 条发布记录)` : ''}</option>`;
    }).join('');
    const versionField = `<div class="formgrid" style="margin-top:14px"><div class="field"><label for="rt-publication">Agent Harness 版本</label><select class="select" id="rt-publication">${pubOptions || `<option value="${esc(currentPubId || '')}">当前版本</option>`}</select><div class="hint">切换版本会写入新的不可变修订；已有会话保持原版本、模型与绑定。</div></div></div>`;
    const runtimeFields = `<p class="form-intro">修改会写入新的不可变服务修订；已有会话保持原修订。</p><div class="formgrid">
      <div class="field"><label for="rt-runtime-kind">实际运行载体</label><select class="select" id="rt-runtime-kind" ${current?.source_type==='custom'?'disabled':''}><option value="container" ${(runtimeCfg.runtime_kind||'container')==='container'?'selected':''}>Container</option><option value="cube" ${runtimeCfg.runtime_kind==='cube'?'selected':''}>Cube microVM</option><option value="vm" ${runtimeCfg.runtime_kind==='vm'?'selected':''}>VM</option></select></div>
      <div class="field"><label>接入方式</label><div class="row">${['http','mcp','a2a','agui'].map(p => `<label class="chip"><input type="checkbox" id="rt-proto-${p}" ${((runtimeCfg.protocols||[runtimeCfg.protocol||'http']).includes(p))?'checked':''}> ${p.toUpperCase()}</label>`).join('')}</div></div>
      <div class="field"><label for="rt-network">网络</label><select class="select" id="rt-network"><option value="public" ${(runtimeCfg.network_mode||'public')==='public'?'selected':''}>公网 / 平台入口</option><option value="vpc" ${runtimeCfg.network_mode==='vpc'?'selected':''}>VPC 内网</option><option value="both" ${runtimeCfg.network_mode==='both'?'selected':''}>公网 + VPC</option></select></div>
      <div class="field"><label for="rt-vpc">VPC</label><select class="select" id="rt-vpc"><option value="">请选择 VPC</option>${(opts.vpcs || []).map(v => `<option value="${esc(v.id)}" ${(runtimeCfg.network_config||{}).vpc_id === v.id ? 'selected' : ''}>${esc(v.name || v.id)} · ${esc(v.cidr || '')}</option>`).join('')}</select></div>
      <div class="field"><label for="rt-idle">空闲超时（秒）</label><input class="input" id="rt-idle" type="number" min="60" max="604800" value="${esc((runtimeCfg.lifecycle||{}).idle_seconds ?? '')}"></div>
      <div class="field"><label for="rt-max">最长运行（秒）</label><input class="input" id="rt-max" type="number" min="60" max="604800" value="${esc((runtimeCfg.lifecycle||{}).max_seconds ?? '')}"></div>
      <div class="field"><label for="rt-cpu">CPU</label><input class="input" id="rt-cpu" value="${esc((runtimeCfg.resources||{}).cpu || '')}"></div>
      <div class="field"><label for="rt-mem">内存</label><input class="input" id="rt-mem" value="${esc((runtimeCfg.resources||{}).memory || '')}"></div>
      <div class="field"><label>会话亲和</label><label class="checkline"><input type="checkbox" id="rt-affinity" ${runtimeCfg.session_affinity?'checked':''}> Session 模式下轮次复用预热池/工作区（best-effort）</label></div>
    </div><div class="small muted">生命周期与 CPU/内存当前对 Container 运行生效；Cube microVM/VM 与网络策略在后续版本。</div>`;
    modal('修改运行配置 · ' + d.name,
      versionField +
      runtimeFields +
      `<div class="formgrid" style="margin-top:14px">${serviceModelField(opts.models, current?.model_connection_id, true)}${backupModelField(opts.models, current?.backup_model_connection_id)}${memoryInstanceField(opts.instances, current?.memory_instance_id, current?.memory_policy || {}, false)}</div>` +
      capabilityOverrideFields(opts, serviceCaps),
      '<button class="btn primary" id="save-runtime">保存并生成新修订</button>');
    bindOverrideToggle();
    bindServiceBindingSlots(opts, serviceCaps);
    $('#rt-network').onchange = () => {
      const vpc = ['vpc','both'].includes($('#rt-network').value);
      $('#rt-vpc').disabled = !vpc;
      if (!vpc) $('#rt-vpc').value = '';
    };
    $('#rt-network').onchange();
    $('#save-runtime').onclick = async () => {
      const model = $('#service-model').value;
      if (!model) return toast('请选择模型网关连接');
      if ($('#service-backup-model').value === model) return toast('备用模型不能与主模型相同');
      if (!['http','mcp','a2a','agui'].some(p => $('#rt-proto-' + p)?.checked)) return toast('至少选择一种接入方式');
      if (['vpc','both'].includes($('#rt-network').value) && !$('#rt-vpc').value) return toast('请选择 VPC');
      const button = $('#save-runtime'); button.disabled = true; button.textContent = '保存中…';
      try {
        const binding = {
          model_connection_id: model,
          backup_model_connection_id: $('#service-backup-model').value || null,
          memory_instance_id: $('#service-memory').value || null,
          memory_policy: memoryPolicyFromForm(),
          capability_bindings: capabilityBindingsFromForm(opts),
          source_type: current?.source_type || 'harness',
          runtime_config: {
            ...runtimeCfg,
            runtime_kind: $('#rt-runtime-kind').value,
            protocols: ['http','mcp','a2a','agui'].filter(p => $('#rt-proto-' + p)?.checked),
            primary_protocol: $('#rt-proto-http')?.checked ? 'http' : (['mcp','a2a','agui'].find(p => $('#rt-proto-' + p)?.checked) || 'http'),
            network_mode: $('#rt-network').value,
            network_config: ['vpc','both'].includes($('#rt-network').value) ? {vpc_id: $('#rt-vpc').value} : {},
            session_affinity: $('#rt-affinity').checked,
            lifecycle: {
              idle_seconds: $('#rt-idle').value ? Number($('#rt-idle').value) : null,
              max_seconds: $('#rt-max').value ? Number($('#rt-max').value) : null},
            resources: {
              ...(($('#rt-cpu').value) ? {cpu: $('#rt-cpu').value} : {}),
              ...(($('#rt-mem').value) ? {memory: $('#rt-mem').value} : {})}
          }
        };
        const selectedPub = $('#rt-publication')?.value || currentPubId;
        if (selectedPub !== currentPubId) {
          await reviewRelease({...binding, publication_id: selectedPub},
            generation => post(`/api/deployments/${id}`, {...binding, publication_id: selectedPub, action: 'switch', reason: '切换 Agent Harness 版本与运行配置', expected_generation: generation}));
          return;
        }
        await post(`/api/deployments/${id}/runtime-binding`, binding);
        closeModal(); toast('运行配置已写入新修订');
        await renderService(id);
      } catch (e) { toast(e.message); button.disabled = false; button.textContent = '保存并生成新修订'; }
    };
  };
  $('#edit-runtime').onclick = openEditRuntime;
  $$('[data-edit-runtime]').forEach(b => b.onclick = openEditRuntime);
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
    modal('切换服务版本', `<p class="form-intro">切换会写入新的不可变服务修订；已有会话保持原版本和模型。</p><div class="field"><label>选择发布版本</label><select class="select" id="switch-pub">${opts}</select></div><div class="formgrid">${serviceModelField(models.items || [], current?.model_connection_id)}${memoryInstanceField(instances.items || [], current?.memory_instance_id, current?.memory_policy || {}, false)}</div>`, '<button class="btn primary" id="do-switch">确认切换</button>');
    $('#do-switch').onclick = () => { const pub = $('#switch-pub').value; const connection = $('#service-model').value || null; const memory = $('#service-memory').value || null; const policy = memoryPolicyFromForm(); closeModal(); switchTo(pub, null, connection, memory, policy); };
  };
}

async function renderSessionStores() {
  setCrumb('会话存储');
  const data = await get('/api/session-stores');
  const items = data.items || [];
  view.innerHTML = pageHead('会话存储', '每个智能体服务拥有独立逻辑会话存储；按最终用户和会话进入管理，不在此平铺全部会话。', '') +
    `<div class="card">${items.length ? `<table class="table"><thead><tr><th>存储</th><th>智能体服务</th><th>模式</th><th>最终用户</th><th>活动 / 总会话</th><th>创建</th><th></th></tr></thead><tbody>${items.map(s => `<tr><td><b>${esc(s.name)}</b><div class="tiny muted mono">${esc(s.id)}</div></td><td>${esc(s.deployment_name)}</td><td>${esc(serviceModeLabel(s.service_mode))}</td><td>${s.end_users}</td><td>${s.active_sessions} / ${s.total_sessions}</td><td>${new Date(s.created_at).toLocaleString()}</td><td><button class="btn small" data-store-open="${esc(s.id)}">打开</button></td></tr>`).join('')}</tbody></table>` : empty('还没有会话存储。创建智能体服务后自动生成。')}</div>`;
  $$('[data-store-open]').forEach(b => b.onclick = () => nav('session-stores', b.dataset.storeOpen));
}

async function renderSessionStore(id) {
  setCrumb('会话存储');
  const [store, sessions] = await Promise.all([
    get('/api/session-stores/' + id),
    get('/api/session-stores/' + id + '/sessions').catch(() => ({items: []}))
  ]);
  const items = sessions.items || [];
  view.innerHTML = pageHead(store.name, '该存储专属一个智能体服务；会话按最终用户和会话进入，不跨服务共享。',
    `<button class="btn" id="store-back">返回列表</button><button class="btn" id="store-service">打开服务</button>`) +
    `<div class="stats"><div class="stat"><span>智能体服务</span><b class="small" style="font-size:13px">${esc(store.deployment_name)}</b><small>${esc(serviceModeLabel(store.service_mode))}</small></div>
      <div class="stat"><span>最终用户</span><b>${store.end_users}</b><small>共享边界</small></div>
      <div class="stat"><span>活动会话</span><b>${store.active_sessions}</b><small>总 ${store.total_sessions}</small></div>
      <div class="stat"><span>存储类型</span><b class="small" style="font-size:13px">${esc(store.store_type)}</b><small>逻辑专属</small></div></div>
     <div class="card"><h2>会话</h2>${items.length ? `<table class="table"><thead><tr><th>会话</th><th>最终用户</th><th>项目</th><th>状态</th><th>创建</th><th></th></tr></thead><tbody>${items.map(s => `<tr><td><b>${esc(s.title || '会话 ' + s.id.slice(0,6))}</b><div class="tiny muted">${esc(s.id.slice(0,8))}</div></td><td>${esc(s.end_user_id || '-')}</td><td>${esc(s.project_id || '-')}</td><td>${statusBadge(s.state)}</td><td>${new Date(s.created_at).toLocaleString()}</td><td><button class="btn small" data-session="${esc(s.id)}">打开</button></td></tr>`).join('')}</tbody></table>` : empty('该存储还没有会话。')}</div>`;
  $('#store-back').onclick = () => nav('session-stores');
  $('#store-service').onclick = () => nav('services', store.deployment_id);
  $$('[data-session]').forEach(b => b.onclick = () => nav('sessions', b.dataset.session));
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
  setCrumb('会话与运行');
  const session = await get('/api/sessions/' + id);
  const [turns, files, versions, approvals, toolSessions, artifacts, serviceUsage] = await Promise.all([
    get('/api/sessions/' + id + '/turns'), get('/api/sessions/' + id + '/files'),
    get('/api/agents/' + session.agent_id + '/versions'),
    get('/api/approvals?state=PENDING&session_id=' + encodeURIComponent(id)).catch(e => ({error: e.message})),
    get('/api/tool-sessions?agent_session_id=' + encodeURIComponent(id)).catch(() => ({items: []})),
    get('/api/sessions/' + id + '/workspace/artifacts').catch(e => ({error: e.message})),
    get('/api/usage/services').catch(() => ({items: []}))
  ]);
  const ts = turns.items || [];
  const isLongTurn = turn => {
    const input = String(turn.input || '');
    const output = String(turn.error || turn.assistant_message || '');
    return input.length > 240 || output.length > 500 || (input + '\n' + output).split('\n').length > 6;
  };
  const turnOpen = turn => turnOpenState.has(turn.id) ? turnOpenState.get(turn.id) : !isLongTurn(turn);
  const turnPreview = turn => {
    const text = String(turn.input || '').replace(/\s+/g, ' ').trim();
    return text ? (text.length > 110 ? text.slice(0, 110) + '…' : text) : '（无输入）';
  };
  const svcUsage = (serviceUsage.items || []).find(x => x.deployment_id === session.deployment_id) || {};
  const sessionVersion = (versions.items || []).find(v => v.id === session.version_id);
  const versionSeq = sessionVersion?.seq;
  const resumedTurns = new Set(ts.map(turn => turn.resume_of));
  const fs = files.items || [];
  const artifactList = artifacts.items || [];
  const artifactByName = new Map(artifactList.map(a => [a.name, a]));
  const fileNames = new Set(fs.map(f => f.name));
  const artifactOnly = artifactList.filter(a => !fileNames.has(a.name));
  const mergedFileRows = fs.map(f => {
    const artifact = artifactByName.get(f.name);
    const isArtifact = !!(f.artifact || artifact);
    return `<tr><td><b>${esc(f.name)}</b>${isArtifact ? ' <span class="tag">产物</span>' : ''}</td><td>v${esc(f.version)}</td><td>${esc(isArtifact ? '执行产物' : '工作文件')}</td><td>${artifact ? esc(new Date(artifact.expires_at).toLocaleString()) : '-'}</td><td class="mono small">${artifact ? esc(String(artifact.execution_id || '').slice(0, 12)) : '-'}</td><td><div class="actions"><button class="btn small" data-preview="${esc(f.name)}">预览</button><button class="btn small" data-download="${esc(f.name)}">下载</button><button class="btn small" data-history="${esc(f.name)}">历史</button>${artifact && session.project_id ? `<button class="btn small" data-artifact-share="${esc(artifact.id)}">共享到本项目</button>` : ''}</div></td></tr>`;
  }).join('') + artifactOnly.map(a => `<tr><td><b>${esc(a.name)}</b> <span class="tag">产物</span></td><td>v${esc(a.file_version)}</td><td>执行产物</td><td>${esc(new Date(a.expires_at).toLocaleString())}</td><td class="mono small">${esc(String(a.execution_id || '').slice(0, 12))}</td><td><div class="actions"><button class="btn small" data-artifact-download="${esc(a.id)}" data-artifact-name="${esc(a.name)}">下载</button>${session.project_id ? `<button class="btn small" data-artifact-share="${esc(a.id)}">共享到本项目</button>` : ''}</div></td></tr>`).join('');
  const hasFileOrArtifact = fs.length || artifactOnly.length;
  view.innerHTML = pageHead((session.debug ? '调试会话 ' : '会话 ') + id.slice(0, 8), `服务版本 ${versionSeq ? 'v' + versionSeq : session.version_id.slice(0,6)} · ${session.state} · ${session.application_id ? '客户应用 / ' + (session.end_user_id || '最终用户') : (session.debug ? '调试 Harness' : '开发者会话')}`,
    `${session.deployment_id && !session.debug ? '<button class="btn" id="session-service">打开服务</button>' : ''}<button class="btn" id="back-sessions">${session.debug ? '返回智能体' : '返回会话存储'}</button>${session.state === 'ACTIVE' ? '<button class="btn danger" id="close-session">关闭会话</button>' : ''}`) +
    (!session.debug ? `<div class="notice" style="margin-bottom:12px">固定版本 v${esc(versionSeq || '—')} · 修订 ${esc(session.service_revision_id?.slice(0, 8) || '—')} · ${esc(runtimeLabel(session.runtime_config?.runtime_kind || sessionVersion?.runtime_kind || ''))}</div>` : '') +
    (session.debug ? `<div class="notice" style="margin-bottom:12px"><b>调试会话</b>由智能体调试临时创建，不占用智能体服务的会话存储；关闭后可随时从智能体重新发起。</div>` : '') +
    (!session.debug ? `<div class="stats"><div class="stat"><span>会话状态</span><b style="font-size:18px">${esc(session.state)}</b><small>${esc(runtimeLabel(session.runtime_config?.runtime_kind || sessionVersion?.runtime_kind || ''))}</small></div><div class="stat"><span>轮次</span><b>${ts.length}</b><small>成功 ${ts.filter(t => t.state === 'SUCCEEDED').length}</small></div><div class="stat"><span>Workspace 文件</span><b>${fs.length}</b><small>产物 ${(artifacts.items || []).length}</small></div><div class="stat"><span>服务用量</span><b>${svcUsage.turns ?? ts.length}</b><small>模型 ${svcUsage.model_calls ?? 0} 次 · ${svcUsage.input_tokens ?? 0}/${svcUsage.output_tokens ?? 0} tokens</small></div></div>` : '') +
    `<div class="grid g2"><div class="card"><h2>轮次</h2>${approvals.error ? `<div class="notice warn" role="alert">审批读取失败：${esc(approvals.error)}</div>` : ''}${(approvals.items || []).length ? `<div class="card" style="border-color:var(--warn-line);background:var(--warn-soft);margin-bottom:12px"><h2 style="margin-bottom:10px">本会话待审批</h2>${(approvals.items || []).map(a => { const policy = approvalPolicy(a); return `<div class="approval-card" style="background:#fff"><div class="approval-head"><div><b>${esc(a.kind === 'loop' ? 'Loop 启动审批' : a.kind === 'tool' ? '工具调用审批' : a.kind || '审批')}</b><div class="small muted">策略层 ${esc(policy.layer)} · 版本 ${esc(policy.version)} · Job ${esc(String(a.parent_job_id || '').slice(0, 8))}</div></div><span class="badge warn">待审批</span></div><div class="reason"><b>触发原因：</b>${esc(String(policy.reason).slice(0, 300))}</div><div class="actions"><button class="btn small primary" data-approve="${esc(a.id)}" type="button">批准</button><button class="btn small danger" data-reject="${esc(a.id)}" type="button">拒绝</button></div></div>`; }).join('')}<div class="small muted">批准后轮次继续执行；拒绝后轮次进入失败终态并记录策略原因。</div></div>` : ''}${ts.length ? ts.map(t => {
        const open = turnOpen(t);
        const longTurn = isLongTurn(t);
        const output = t.error || t.assistant_message || '';
        return `<div class="turn-item${open ? ' open' : ''}">
          <div class="turn-head">
            <button type="button" class="turn-toggle" data-turn-toggle="${esc(t.id)}" aria-expanded="${open}" aria-controls="turn-body-${esc(t.id)}" title="${open ? '收起' : '展开'}">
              <span class="turn-caret" aria-hidden="true">${open ? '▾' : '▸'}</span>
              <span class="turn-title">第 ${t.seq} 轮</span>
              <span class="turn-preview">${esc(turnPreview(t))}</span>
              ${longTurn ? '<span class="tag gray">长内容</span>' : ''}
            </button>
            <div class="actions">${statusBadge(t.state)} <button class="btn small" data-evidence="${t.id}">证据</button>${sessionVersion?.mode === 'configured' && ['RUNNING','RECOVERING'].includes(t.state) ? (t.pause_requested ? '<span class="small muted">等待安全点</span>' : `<button class="btn small" data-pause="${esc(t.id)}">暂停</button>`) : ''}${['QUEUED','RUNNING','RECOVERING','PAUSED'].includes(t.state) && !resumedTurns.has(t.id)?`<button class="btn small danger" data-cancel="${esc(t.id)}">取消</button>`:''}${['FAILED','PAUSED'].includes(t.state) && !resumedTurns.has(t.id) && t.checkpoint_safe && !ts.some(x=>['QUEUED','RUNNING','RECOVERING'].includes(x.state))?`<button class="btn small" data-resume="${t.id}">从安全点续跑</button>`:''}</div>
          </div>
          <div class="turn-body${open ? '' : ' hidden'}" id="turn-body-${esc(t.id)}">
            <div class="turn-block"><div class="turn-role">用户输入</div><pre class="turn-text">${esc(t.input || '')}</pre></div>
            <div class="turn-block"><div class="turn-role">${t.error ? '错误' : '助手回复'}</div><pre class="turn-text${t.error ? ' turn-error' : ''}">${esc(output || '（暂无输出）')}</pre></div>
          </div>
        </div>`;
      }).join('') : empty('还没有轮次。')}
      <div class="turn-composer"><textarea class="textarea turn-input" id="turn-input" rows="3" placeholder="输入下一轮内容（支持多行，可拖动调整高度；Ctrl/⌘+Enter 发送）"></textarea><button class="btn primary" id="send-turn">发送</button></div></div>
      <div class="card"><h2>工作文件与产物</h2>
        ${artifacts.error ? `<div class="notice warn">执行产物读取失败：${esc(artifacts.error)}</div>` : ''}
        ${hasFileOrArtifact ? `<table class="table no-tools session-files-table"><thead><tr><th>文件</th><th>版本</th><th>来源</th><th>有效期至</th><th>执行</th><th>操作</th></tr></thead><tbody>${mergedFileRows}</tbody></table>` : empty('暂无文件或产物。')}
        <div class="row" style="margin-top:12px"><input class="input" id="file-name" placeholder="文件名" style="max-width:160px"><input type="file" id="file-input"><button class="btn" id="upload">上传</button></div><pre id="file-preview" class="hidden" style="max-height:260px;overflow:auto;background:#f8fafc;padding:10px;border-radius:8px"></pre></div></div>
      <div class="card" style="margin-top:16px"><h2>工具会话</h2><div class="small muted" style="margin-bottom:8px">Code/Browser 工具版本与调用记录；按工具版本复用独立运行环境；关闭工具会话后释放运行环境，已回写文件保留。</div>${(toolSessions.items || []).length ? `<table class="table"><thead><tr><th>工具版本</th><th>类型</th><th>状态</th><th>调用次数</th><th>最近使用</th><th></th></tr></thead><tbody>${toolSessions.items.map(t => `<tr><td class="mono">${esc(t.tool_version_id)}</td><td>${esc(t.tool_kind || '-')}</td><td>${statusBadge(t.state)}</td><td>${t.invocation_count}</td><td>${new Date(t.last_used_at).toLocaleString()}</td><td><div class="actions"><button class="btn small" data-ts-invocations="${t.id}">调用记录</button>${t.state === 'ACTIVE' ? `<button class="btn small danger" data-ts-close="${t.id}">关闭</button>` : ''}</div></td></tr>`).join('')}</tbody></table>` : '<div class="small muted">还没有工具会话。</div>'}</div>`;
  if ($('#session-service')) $('#session-service').onclick = () => nav('services', session.deployment_id);
  $('#back-sessions').onclick = () => session.debug
    ? nav('agents', session.agent_id)
    : (session.session_store_id ? nav('session-stores', session.session_store_id) : nav('sessions'));
  $('#send-turn').disabled = session.state !== 'ACTIVE' || Boolean(session.worker_workspace && ts.length);
  $$('[data-artifact-download]').forEach(b => b.onclick = async () => {
    try {
      const r = await fetch(`/api/sessions/${id}/workspace/artifacts/${b.dataset.artifactDownload}/download`, {headers:{Authorization:'Bearer '+TOKEN}});
      if (!r.ok) throw new Error('无法下载产物');
      const url = URL.createObjectURL(await r.blob());
      const link = document.createElement('a'); link.href = url; link.download = b.dataset.artifactName; link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) { toast(e.message); }
  });
  $$('[data-artifact-share]').forEach(b => b.onclick = async () => {
    try {
      await post(`/api/sessions/${id}/workspace/artifacts/${b.dataset.artifactShare}/share`, {project_id: session.project_id});
      toast('已共享到项目');
    } catch (e) { toast(e.message); }
  });
  if ($('#close-session')) $('#close-session').onclick = () => {
    modal('关闭会话', '<p>关闭后不能继续发送消息，历史记录和文件保留。有活动轮次时请先取消或等待完成。</p><div id="close-error" class="notice warn hidden" role="alert"></div>', '<button class="btn danger" id="confirm-close">确认关闭会话</button>');
    $('#confirm-close').onclick = async () => {
      const b = $('#confirm-close'); b.disabled = true;
      try { await post(`/api/sessions/${id}/close`, {}); const send = $('#send-turn'); if (send) send.disabled = true; closeModal(); await renderSession(id); }
      catch(e) { if ($('#close-error')) { $('#close-error').textContent = e.message; $('#close-error').classList.remove('hidden'); } }
      finally { b.disabled = false; }
    };
  }

  if (ts.some(t => ['QUEUED','RUNNING','RECOVERING'].includes(t.state))) {
    sessionPoll = setTimeout(async () => {
      const cur = activeRoute();
      if (cur.route !== 'sessions' || cur.param !== id) return;
      const input = $('#turn-input')?.value || '';
      const editing = document.activeElement?.id === 'turn-input';
      const selectionStart = editing ? document.activeElement.selectionStart : null;
      const selectionEnd = editing ? document.activeElement.selectionEnd : null;
      const scroll = window.scrollY;
      await route(false, true);
      const field = $('#turn-input');
      if (field && input) field.value = input;
      if (editing && field) {
        field.focus();
        if (selectionStart != null) field.setSelectionRange(selectionStart, selectionEnd);
      }
      window.scrollTo(0, scroll);
    }, 3000);
  }
  const sendTurn = async () => {
    const text = ($('#turn-input')?.value || '').trim();
    if (!text) return;
    try { await post(`/api/sessions/${id}/turns`, {input: text}); toast('已提交'); nav('sessions', id); }
    catch (e) { toast(e.message); }
  };
  $('#send-turn').onclick = sendTurn;
  $('#turn-input')?.addEventListener('keydown', e => {
    if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') { e.preventDefault(); sendTurn(); }
  });
  $$('[data-turn-toggle]').forEach(btn => btn.onclick = () => {
    const item = btn.closest('.turn-item');
    const body = item?.querySelector('.turn-body');
    if (!body) return;
    const opened = body.classList.contains('hidden');
    body.classList.toggle('hidden', !opened);
    item.classList.toggle('open', opened);
    btn.setAttribute('aria-expanded', String(opened));
    btn.title = opened ? '收起' : '展开';
    const caret = btn.querySelector('.turn-caret');
    if (caret) caret.textContent = opened ? '▾' : '▸';
    turnOpenState.set(btn.dataset.turnToggle, opened);
  });
  $$('[data-pause]').forEach(button => button.onclick = async () => {
    try {
      await post(`/api/turns/${button.dataset.pause}/pause`, {});
      toast('已请求暂停，等待安全点');
      nav('sessions', id);
    } catch (error) {
      toast(error.message);
    }
  });
  $$('[data-cancel]').forEach(b => b.onclick = async () => { try { await post(`/api/turns/${b.dataset.cancel}/cancel`, {}); toast('已取消'); nav('sessions', id); } catch (e) { toast(e.message); } });
  $$('[data-resume]').forEach(b => b.onclick = async () => { try { await post(`/api/turns/${b.dataset.resume}/resume`, {}); toast('已从安全点续跑'); nav('sessions', id); } catch (e) { toast(e.message); } });
  const decideApproval = action => async event => { try { await post(`/api/approvals/${event.currentTarget.dataset[action]}/decide`, {action}); toast(action === 'approve' ? '已批准' : '已拒绝'); nav('sessions', id); } catch (e) { toast(e.message); } };
  $$('[data-approve]').forEach(b => b.onclick = decideApproval('approve'));
  $$('[data-reject]').forEach(b => b.onclick = decideApproval('reject'));
  $$('[data-evidence]').forEach(b => b.onclick = async () => {
    try {
      const t = await get('/api/turns/' + b.dataset.evidence);
      const evidence = await get(`/api/turns/${t.id}/evidence`);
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
      modal('执行证据 · 第 ' + t.seq + ' 轮', `<dl class="kv"><dt>状态</dt><dd>${statusBadge(t.state)}</dd><dt>失败解释</dt><dd>${esc(evidence.failure?.summary || '—')}${evidence.error ? `<div class="small muted">${esc(evidence.error)}</div>` : ''}${evidence.failure?.termination?' · '+esc(evidence.failure.termination):''}</dd><dt>服务修订</dt><dd>${esc(evidence.service_revision_id || '—')}</dd><dt>会话</dt><dd>${esc(evidence.session_id)}</dd><dt>资源释放</dt><dd>${esc(evidence.resource?.release_state || '—')}</dd><dt>会话当前产物</dt><dd>${(evidence.artifacts||[]).map(a=>esc(a.name)).join('、') || '无'}</dd><dt>执行</dt><dd>${esc(e.id || '-')}</dd><dt>Job</dt><dd>${esc(e.job_id || '-')}</dd><dt>版本</dt><dd>${esc(e.version_id || '-')}</dd><dt>实例</dt><dd>${esc(e.runtime_kind || '-')}</dd><dt>模型调用</dt><dd>${e.model_calls ?? 0}</dd><dt>输入/输出 token</dt><dd>${e.input_tokens ?? 0} / ${e.output_tokens ?? 0}</dd>${summary}</dl>${timeline}${raw}`);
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
  $$('[data-ts-invocations]').forEach(b => b.onclick = async () => {
    try {
      const r = await get('/api/tool-sessions/' + b.dataset.tsInvocations + '/invocations');
      modal('工具调用记录', (r.items || []).length ? `<table class="table"><thead><tr><th>状态</th><th>Job</th><th>版本</th><th>时间</th></tr></thead><tbody>${r.items.map(x => `<tr><td>${statusBadge(x.state)}</td><td class="mono">${esc((x.job_id || '-').slice(0, 8))}</td><td class="mono">${esc((x.tool_version_id || '-').slice(0, 16))}</td><td>${new Date(x.created_at).toLocaleString()}</td></tr>`).join('')}</tbody></table>` : '<div class="small muted">暂无调用记录。</div>');
    } catch (e) { toast(e.message); }
  });
  $$('[data-ts-close]').forEach(b => b.onclick = async () => {
    try { await post('/api/tool-sessions/' + b.dataset.tsClose + '/close', {}); toast('工具会话已关闭'); nav('sessions', id); }
    catch (e) { toast(e.message); }
  });
  $('#upload').onclick = async () => {
    const file = $('#file-input').files[0]; if (!file) return toast('选择文件');
    const raw = await file.arrayBuffer(); let bin=''; const bytes=new Uint8Array(raw); for (let i=0;i<bytes.length;i++) bin += String.fromCharCode(bytes[i]);
    try { await post(`/api/sessions/${id}/files`, {name: $('#file-name').value || file.name, content_b64: btoa(bin)}, 60000); toast('已上传'); nav('sessions', id); } catch (e) { toast(e.message); }
  };
}

async function renderApps() {
  setCrumb('客户接入');
  const apps = (await get('/api/applications')).items || [];
  const service = activeRoute().service;
  view.innerHTML = pageHead('客户应用', '客户应用通过服务端凭据绑定智能体服务；浏览器和前端代码包不接触长期应用密钥。', '') +
    `<div class="card" style="margin-bottom:16px"><h2>新建客户应用</h2><div class="row"><input class="input" id="app-name" placeholder="应用名称" style="max-width:280px"><button class="btn primary" id="create-app">创建</button></div></div>
     <div class="card">${apps.length ? `<table class="table"><thead><tr><th>名称</th><th>状态</th><th>操作</th></tr></thead><tbody>${apps.map(a => `<tr><td><b>${esc(a.name)}</b></td><td>${statusBadge(a.state || 'ACTIVE')}</td><td><div class="actions"><button class="btn small" data-app="${a.id}">打开</button>${lifecycleActions('applications', a)}</div></td></tr>`).join('')}</tbody></table>` : empty('还没有客户应用。创建应用后绑定服务并签发服务端凭据。')}</div>`;
  $('#create-app').onclick = async () => { const name=$('#app-name').value.trim(); if(!name)return toast('请输入名称'); try{const a=await post('/api/applications',{name});nav('apps',a.id,{service})}catch(e){toast(e.message)} };
  $$('[data-app]').forEach(b => b.onclick=()=>nav('apps',b.dataset.app,{service}));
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
  const selectedService = activeRoute().service;
  const primaryBinding = bs.find(d => d.id === selectedService) || bs[0];
  const bindingRevs = {};
  await Promise.all(bs.map(async d => {
    const revs = await get('/api/deployments/' + d.id + '/revisions').catch(() => ({items: []}));
    bindingRevs[d.id] = (revs.items || [])[0] || null;
  }));
  const endpointCards = bs.map(d => {
    const rev = bindingRevs[d.id] || {};
    const cfg = rev.runtime_config || {};
    const protocols = (cfg.protocols || [cfg.protocol || 'http']).map(protocolLabel);
    return `<div class="call-card"><b>${esc(d.name)}</b><div class="small muted">${esc(runtimeLabel(cfg.runtime_kind || ''))} · 当前修订 r${esc(d.generation ?? '-')} · 协议 ${esc(protocols.join(' / ') || 'HTTP')}</div><div style="margin-top:8px"><div class="mono">POST /v1/endpoints/${esc(d.id)}/sessions</div>${protocols.includes('MCP') ? `<div class="mono">POST /v1/endpoints/${esc(d.id)}/mcp</div>` : ''}${protocols.includes('A2A') ? `<div class="mono">GET /v1/endpoints/${esc(d.id)}/a2a</div>` : ''}</div></div>`;
  }).join('');
  view.innerHTML = pageHead(app.name, '客户应用通过服务端凭据绑定智能体服务；凭据只显示一次，浏览器不保存。',
    `<button class="btn" id="back-apps">返回列表</button><button class="btn" id="app-experience">体验配置</button>${lifecycleActions('applications', app)}<button class="btn primary" id="issue">签发凭据</button>`) +
    `<div class="grid g2"><div class="grid" style="gap:16px"><div class="card"><h2>接入概览</h2><div class="notice warn">应用凭据只显示一次。复制后放入客户后端环境变量；不要写入浏览器、前端代码包、localStorage/sessionStorage 或持久缓存。</div><pre class="codebox" style="margin-top:12px">AGENTONE_BASE_URL=${location.origin}
AGENTONE_APP_ID=${esc(app.id)}
AGENTONE_DEPLOYMENT_ID=${esc(primaryBinding ? primaryBinding.id : '<先绑定服务>')}
AGENTONE_APP_TOKEN=••••••••••  # 仅服务端，签发时显示一次</pre><div class="small muted" style="margin-top:6px">应用 ID 与绑定服务 ID 已自动填充；令牌只在签发弹窗显示一次。</div></div>
      ${bs.length ? `<div class="card"><h2>外部调用入口</h2><p class="small muted">凭据只用于客户后端签名调用；HTTP、MCP、A2A 路径按绑定 Runtime 当前修订启用的协议提供。</p><div class="call-grid">${endpointCards}</div><pre class="codebox" style="margin-top:12px">POST ${location.origin}/v1/endpoints/${esc(primaryBinding ? primaryBinding.id : '<Runtime ID>')}/sessions
Authorization: Bearer &lt;应用凭据&gt;
X-AgentOne-End-User: &lt;最终用户&gt;
X-AgentOne-Timestamp: &lt;Unix 秒&gt;
X-AgentOne-Signature: &lt;HMAC-SHA256(application_id:end_user_id:timestamp)&gt;</pre></div>` : ''}
      <div class="card"><h2>服务绑定与入口</h2>${bs.length ? `<table class="table"><thead><tr><th>Runtime</th><th>当前修订</th><th>支持的入口</th><th></th></tr></thead><tbody>${bs.map(d => { const rev = bindingRevs[d.id] || {}; const cfg = rev.runtime_config || {}; const protocols = (cfg.protocols || [cfg.protocol || 'http']).map(protocolLabel); return `<tr><td><b>${esc(d.name)}</b><div class="tiny muted mono">${esc(d.id)}</div></td><td>r${esc(d.generation ?? '-')}</td><td>${protocols.map(p => `<span class="tag gray">${esc(p)}</span>`).join(' ')}</td><td><button class="btn small danger" data-unbind="${d.id}">解绑</button></td></tr>`; }).join('')}</tbody></table>` : empty('尚未绑定 Runtime。')}
        <div class="row" style="margin-top:12px"><select class="select" id="bind-service" style="max-width:320px">${ds.map(d => `<option value="${esc(d.id)}" ${d.id === selectedService ? 'selected' : ''}>${esc(d.name)}</option>`).join('')}</select><button class="btn" id="bind">绑定服务</button></div></div></div>
      <div class="grid" style="gap:16px"><div class="card"><h2>凭据</h2>${cs.length ? `<table class="table"><thead><tr><th>标签</th><th>状态</th><th></th></tr></thead><tbody>${cs.map(c => `<tr><td>${esc(c.label || '-')}</td><td>${statusBadge(c.state)}</td><td><button class="btn small danger" data-revoke="${c.id}">撤销</button></td></tr>`).join('')}</tbody></table>` : empty('还没有凭据。')}</div>
        <div class="card"><h2>最终用户</h2>${endUsers.length ? `<div class="list">${endUsers.map(u => `<div class="listrow"><div><b>${esc(u)}</b><span>${ss.filter(s=>s.end_user_id===u).length} 个会话</span></div><span class="badge ok">隔离范围</span></div>`).join('')}</div>` : '<div class="small muted">还没有最终用户会话。最终用户必须由客户后端断言。</div>'}</div>
        <div class="card"><h2>会话</h2>${ss.length ? `<table class="table"><thead><tr><th>会话</th><th>用户</th><th>状态</th><th></th></tr></thead><tbody>${ss.slice(0,8).map(s => `<tr><td>${esc(s.title || s.id.slice(0,8))}</td><td>${esc(s.end_user_id || '-')}</td><td>${statusBadge(s.state)}</td><td><button class="btn small" data-session="${s.id}">打开</button></td></tr>`).join('')}</tbody></table>` : '<div class="small muted">暂无会话。</div>'}</div></div></div>`;
  bindLifecycle((kind, resource, action) => action === 'delete' ? nav('apps') : renderApp(id));
  $('#issue').disabled = app.state !== 'ACTIVE';
  $('#bind').disabled = app.state !== 'ACTIVE';
  $('#app-experience').onclick = () => nav('app-experience', id);
  $('#back-apps').onclick = () => nav('apps', '', selectedService ? {service: selectedService} : {});
  $('#issue').onclick = async () => {
    try {
      const c = await post(`/api/applications/${id}/credentials`, {label: 'console'});
      modal('应用凭据（只显示一次）', `<div class="notice warn">复制到客户后端环境变量。关闭后不再显示；不要写入浏览器或前端代码包。</div><pre class="codebox" id="issued-token" style="margin-top:10px">${esc(c.token)}</pre>`, '<button class="btn primary" id="copy-token">复制凭据</button>');
      $('#copy-token').onclick = async () => {
        try {
          await navigator.clipboard.writeText(c.token);
          toast('已复制；请放入客户后端');
        } catch {
          const range = document.createRange();
          range.selectNodeContents($('#issued-token'));
          window.getSelection().removeAllRanges();
          window.getSelection().addRange(range);
          toast('凭据已选中，请手动复制');
        }
      };
      modalOnClose = () => {
        const current = activeRoute();
        if (current.route === 'apps' && current.param === id) route(false, true);
      };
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
  const mcp = await get('/api/mcp/service').catch(() => ({}));
  view.innerHTML = pageHead('知识与工具', 'Skills、知识库与固定 MCP 的入口。', '') +
    `<div class="grid g2">
      <div class="card"><h2>Skills</h2><p class="muted">技能以包形式管理：指令、参数契约、随包文件、不可变版本与使用方。</p><div class="row" style="margin-top:12px"><button class="btn primary" data-nav="skills">打开技能</button></div></div>
      <div class="card"><h2>知识库</h2><p class="muted">文档按知识库组织，支持 PDF / DOCX / Markdown / HTML / TXT，上传后解析、分块、索引，并可在页面做检索调试。</p><div class="row" style="margin-top:12px"><button class="btn primary" data-nav="knowledge">打开知识库</button></div></div>
      <div class="card"><h2>MCP</h2><p class="muted">固定只读 MCP 与客户注册的外部 MCP 服务；外部工具按目录绑定并带审计。</p><div class="row" style="margin-top:12px"><button class="btn primary" data-nav="mcp">打开 MCP</button></div></div></div>`;
  bindNav();
}

function fmtBytes(n) {
  n = Number(n || 0);
  if (n >= 1024 ** 3) return (n / 1024 ** 3).toFixed(2) + ' GiB';
  if (n >= 1024 ** 2) return (n / 1024 ** 2).toFixed(1) + ' MiB';
  if (n >= 1024) return (n / 1024).toFixed(1) + ' KiB';
  return n + ' B';
}
function registryHost() { return location.hostname + ':30500'; }
function shortDigest(d) { return d ? d.slice(0, 19) + '…' + d.slice(-6) : '-'; }

async function renderImages() {
  setCrumb('镜像仓库');
  const data = await get('/api/images/repositories');
  const items = data.items || [];
  view.innerHTML = pageHead('镜像仓库', '管理容器 / VM / microVM 镜像仓库、版本、扫描与审批；部署只引用已批准 digest。', '') +
    `<div class="card"><h2>新建仓库</h2><div class="formgrid">
       <div class="field"><label>名称</label><input class="input" id="img-name" placeholder="team-a-images"></div>
       <div class="field"><label>配额 (GiB)</label><input class="input" id="img-quota" type="number" min="1" max="1024" value="10"></div>
       <div class="field"><label>运行时</label><div class="row"><label class="chip"><input type="checkbox" class="img-kind" value="container" checked> Container</label><label class="chip"><input type="checkbox" class="img-kind" value="cube"> microVM</label><label class="chip"><input type="checkbox" class="img-kind" value="vm"> VM</label></div></div>
       <div class="field"><label>&nbsp;</label><label class="chip"><input type="checkbox" id="img-capture"> 允许从实例导出</label></div>
       <div class="field"><label>&nbsp;</label><button class="btn primary" id="img-create">创建仓库</button></div>
     </div><div class="small muted" style="margin-top:8px">命名空间格式：agentone/&lt;owner8&gt;/&lt;名称&gt;；推送地址 ${esc(registryHost())}。</div></div>
     <div class="card"><h2>仓库</h2>${items.length ? `<table class="table"><thead><tr><th>名称</th><th>命名空间</th><th>运行时</th><th>版本</th><th>已用配额</th><th>状态</th><th></th></tr></thead><tbody>${items.map(r => `<tr><td><b>${esc(r.name)}</b>${r.in_use ? ' <span class="tag">使用中</span>' : ''}</td><td class="mono">${esc(r.namespace)}</td><td>${(r.runtime_kinds || []).map(runtimeLabel).join(' / ')}</td><td>${r.approved_count}/${r.version_count}${r.pending_count ? ` <span class="small muted">· ${r.pending_count} 待审批</span>` : ''}</td><td>${fmtBytes(r.used_bytes)} / ${fmtBytes(r.quota_bytes)}</td><td>${statusBadge(r.state)}</td><td><button class="btn small" data-image-open="${r.id}">打开</button></td></tr>`).join('')}</tbody></table>` : empty('还没有镜像仓库。创建后按页面指引用 podman 推送。')}</div>`;
  $('#img-create').onclick = async () => {
    const kinds = $$('.img-kind').filter(x => x.checked).map(x => x.value);
    try {
      const repo = await post('/api/images/repositories', {
        name: $('#img-name').value.trim(),
        runtime_kinds: kinds,
        quota_bytes: Math.max(1, Number($('#img-quota').value || 10)) * 1024 ** 3,
        capture_enabled: $('#img-capture').checked,
      });
      toast('仓库已创建');
      nav('images', repo.id);
    } catch (e) { toast(e.message); }
  };
  $$('[data-image-open]').forEach(b => b.onclick = () => nav('images', b.dataset.imageOpen));
}

async function renderImage(id) {
  setCrumb('镜像仓库');
  const [repo, versionsResp, accountsResp, credentialsResp, capturesResp] = await Promise.all([
    get('/api/images/repositories/' + id),
    get(`/api/images/repositories/${id}/versions`),
    get(`/api/images/repositories/${id}/accounts`),
    get(`/api/images/repositories/${id}/credentials`),
    get(`/api/images/repositories/${id}/captures`),
  ]);
  const versions = versionsResp.items || [];
  const accounts = accountsResp.items || [];
  const credentials = credentialsResp.items || [];
  const captures = capturesResp.items || [];
  const host = registryHost();
  const stateActions = repo.state === 'ACTIVE'
    ? `<button class="btn danger" data-img-state="offline">下线</button>`
    : repo.state === 'OFFLINE'
      ? `<button class="btn" data-img-state="restore">恢复</button><button class="btn danger" data-img-state="delete" ${repo.in_use ? 'disabled title="仍被智能体引用"' : ''}>删除</button>`
      : '';
  view.innerHTML = pageHead(repo.name, repo.namespace,
      `<button class="btn" id="img-back">返回列表</button>${stateActions}`) +
    `<div class="card"><h2>概览</h2><dl class="kv">
       <dt>命名空间</dt><dd class="mono">${esc(repo.namespace)}</dd>
       <dt>运行时</dt><dd>${(repo.runtime_kinds || []).map(runtimeLabel).join(' / ')}</dd>
       <dt>配额</dt><dd>${fmtBytes(repo.used_bytes)} / ${fmtBytes(repo.quota_bytes)}</dd>
       <dt>版本</dt><dd>${repo.approved_count} 已批准 / ${repo.version_count} 个${repo.pending_count ? ` · ${repo.pending_count} 待审批` : ''}</dd>
       <dt>活跃推送账号</dt><dd>${repo.active_accounts}</dd>
       <dt>引用</dt><dd>${repo.in_use ? '仍被智能体草稿/版本/服务引用' : '未被引用'}</dd>
       <dt>导出</dt><dd>${repo.capture_enabled ? '允许从实例导出' : '关闭'}</dd>
       <dt>状态</dt><dd>${statusBadge(repo.state)}</dd>
     </dl></div>
     <div class="card"><h2>推送指引</h2><pre class="codebox">podman login --tls-verify=false ${esc(host)} -u &lt;推送账号&gt;
podman tag &lt;本地镜像&gt; ${esc(host)}/${esc(repo.namespace)}:&lt;标签&gt;
podman push --tls-verify=false ${esc(host)}/${esc(repo.namespace)}:&lt;标签&gt;</pre>
       <div class="small muted" style="margin-top:8px">推送后在下方“登记版本”填入 manifest digest；扫描通过后才能审批，部署只能引用已批准 digest。自签证书可用 <span class="mono">--tls-verify=false</span> 或在节点信任 CA。</div>
     </div>
     <div class="card"><h2>登记版本</h2><div class="formgrid">
       <div class="field"><label>digest</label><input class="input mono" id="ver-digest" placeholder="sha256:..."></div>
       <div class="field"><label>大小 (bytes)</label><input class="input" id="ver-size" type="number" min="1" placeholder="1048576"></div>
       <div class="field"><label>运行时</label><select class="select" id="ver-runtime">${(repo.runtime_kinds || []).map(k => `<option value="${esc(k)}">${runtimeLabel(k)}</option>`).join('')}</select></div>
       <div class="field"><label>来源</label><select class="select" id="ver-source"><option value="upload">upload</option><option value="external">external</option><option value="capture">capture</option></select></div>
       <div class="field"><label>来源引用</label><input class="input" id="ver-ref" placeholder="可选：CI 任务或实例 ID"></div>
       <div class="field"><label>&nbsp;</label><button class="btn primary" id="ver-register">登记版本</button></div>
     </div></div>
     <div class="card"><h2>版本</h2>${versions.length ? `<table class="table"><thead><tr><th>digest</th><th>运行时</th><th>大小</th><th>来源</th><th>扫描</th><th>审批</th><th>使用方</th><th></th></tr></thead><tbody>${versions.map(v => `<tr><td class="mono" title="${esc(v.digest)}">${esc(shortDigest(v.digest))}</td><td>${runtimeLabel(v.runtime_kind)}</td><td>${fmtBytes(v.size_bytes)}</td><td>${esc(v.source)}</td><td>${statusBadge(v.scan_state)}</td><td>${statusBadge(v.approval_state)}</td><td>${v.used_by && v.used_by.length ? v.used_by.map(u => `${esc(u.kind)}: ${esc(u.name || u.id)}`).join('<br>') : '<span class="small muted">未引用</span>'}</td><td><div class="actions">${v.approval_state === 'PENDING' ? `<button class="btn small primary" data-img-approve="${v.id}" ${v.scan_state !== 'PASSED' ? 'disabled title="扫描通过后才能审批"' : ''}>批准</button><button class="btn small danger" data-img-reject="${v.id}">拒绝</button>` : ''}</div></td></tr>`).join('')}</tbody></table>` : empty('还没有版本。推送并登记 digest 后在此审批。')}</div>
     <div class="grid g2">
       <div class="card"><h2>推送账号</h2><div class="row" style="margin-bottom:10px"><label class="chip"><input type="checkbox" id="acct-pull" checked> pull</label><label class="chip"><input type="checkbox" id="acct-push" checked> push</label><button class="btn primary" id="acct-create">签发账号</button></div>
         ${accounts.length ? `<table class="table"><thead><tr><th>用户名</th><th>动作</th><th>状态</th><th></th></tr></thead><tbody>${accounts.map(a => `<tr><td class="mono">${esc(a.username)}</td><td>${(a.actions || []).join(',')}</td><td>${statusBadge(a.state)}</td><td>${a.state === 'ACTIVE' ? `<button class="btn small danger" data-acct-revoke="${a.id}">撤销</button>` : ''}</td></tr>`).join('')}</tbody></table>` : '<div class="small muted">还没有账号。每个仓库同一时间只有一个活跃账号。</div>'}</div>
       <div class="card"><h2>短期拉取凭据</h2><div class="row" style="margin-bottom:10px"><label class="chip"><input type="checkbox" id="cred-pull" checked> pull</label><label class="chip"><input type="checkbox" id="cred-push"> push</label><input class="input" id="cred-ttl" type="number" min="60" max="3600" value="900" style="max-width:100px"> 秒<button class="btn primary" id="cred-create">签发</button></div>
         ${credentials.length ? `<table class="table"><thead><tr><th>ID</th><th>动作</th><th>状态</th><th>过期</th><th></th></tr></thead><tbody>${credentials.map(c => `<tr><td class="mono">${esc(c.id.slice(0, 8))}</td><td>${(c.actions || []).join(',')}</td><td>${statusBadge(c.state)}</td><td>${new Date(c.expires_at).toLocaleString()}</td><td>${c.state === 'ACTIVE' ? `<button class="btn small danger" data-cred-revoke="${c.id}">撤销</button>` : ''}</td></tr>`).join('')}</tbody></table>` : '<div class="small muted">短期凭据用于 registry 拉取/推送，默认 900 秒。</div>'}</div>
     </div>
     <div class="card"><h2>从实例导出</h2><div class="row"><select class="select" id="cap-kind" style="max-width:140px">${(repo.runtime_kinds || []).map(k => `<option value="${esc(k)}">${runtimeLabel(k)}</option>`).join('')}</select><input class="input" id="cap-ref" placeholder="来源实例/容器 ID" style="max-width:320px"><button class="btn primary" id="cap-request" ${repo.capture_enabled ? '' : 'disabled title="仓库未开启导出"'}>请求导出</button></div><div class="small muted" style="margin-top:8px">导出执行器尚未启用；当前只登记请求，供运维审计。</div>${captures.length ? `<table class="table" style="margin-top:10px"><thead><tr><th>来源</th><th>引用</th><th>状态</th><th>时间</th></tr></thead><tbody>${captures.map(c => `<tr><td>${runtimeLabel(c.source_kind)}</td><td class="mono">${esc(c.source_ref)}</td><td>${statusBadge(c.state)}</td><td>${new Date(c.created_at).toLocaleString()}</td></tr>`).join('')}</tbody></table>` : ''}</div>`;
  $('#img-back').onclick = () => nav('images');
  $$('[data-img-state]').forEach(b => b.onclick = async () => {
    try {
      await post(`/api/images/repositories/${id}/state`, {action: b.dataset.imgState});
      toast('已更新');
      nav('images', id);
    } catch (e) { toast(e.message); }
  });
  $('#ver-register').onclick = async () => {
    try {
      await post(`/api/images/repositories/${id}/versions`, {
        digest: $('#ver-digest').value.trim(),
        size_bytes: Number($('#ver-size').value),
        runtime_kind: $('#ver-runtime').value,
        source: $('#ver-source').value,
        source_ref: $('#ver-ref').value.trim() || null,
      });
      toast('版本已登记');
      nav('images', id);
    } catch (e) { toast(e.message); }
  };
  $$('[data-img-approve]').forEach(b => b.onclick = async () => {
    try { await post(`/api/images/versions/${b.dataset.imgApprove}/decide`, {action: 'approve'}); toast('已批准'); nav('images', id); }
    catch (e) { toast(e.message); }
  });
  $$('[data-img-reject]').forEach(b => b.onclick = async () => {
    try { await post(`/api/images/versions/${b.dataset.imgReject}/decide`, {action: 'reject'}); toast('已拒绝'); nav('images', id); }
    catch (e) { toast(e.message); }
  });
  $('#acct-create').onclick = async () => {
    const actions = [];
    if ($('#acct-pull').checked) actions.push('pull');
    if ($('#acct-push').checked) actions.push('push');
    try {
      const acct = await post(`/api/images/repositories/${id}/accounts`, {actions});
      modal('推送账号（只显示一次）', `<div class="notice warn">密码只显示一次，请写入 CI 或节点凭据。</div><pre class="codebox">用户名：${esc(acct.username)}\n密码：${esc(acct.password)}</pre>`);
      await renderImage(id);
    } catch (e) { toast(e.message); }
  };
  $$('[data-acct-revoke]').forEach(b => b.onclick = async () => {
    try { await post(`/api/images/accounts/${b.dataset.acctRevoke}/revoke`, {}); toast('已撤销'); nav('images', id); }
    catch (e) { toast(e.message); }
  });
  $('#cred-create').onclick = async () => {
    const actions = [];
    if ($('#cred-pull').checked) actions.push('pull');
    if ($('#cred-push').checked) actions.push('push');
    try {
      const cred = await post(`/api/images/repositories/${id}/credentials`, {
        actions, ttl: Number($('#cred-ttl').value || 900)});
      modal('短期凭据（只显示一次）', `<div class="notice warn">凭据不可再次查看。</div><pre class="codebox">${esc(cred.token)}</pre>`);
      await renderImage(id);
    } catch (e) { toast(e.message); }
  };
  $$('[data-cred-revoke]').forEach(b => b.onclick = async () => {
    try { await post(`/api/images/credentials/${b.dataset.credRevoke}/revoke`, {}); toast('已撤销'); nav('images', id); }
    catch (e) { toast(e.message); }
  });
  $('#cap-request').onclick = async () => {
    try {
      await post(`/api/images/repositories/${id}/captures`, {
        source_kind: $('#cap-kind').value, source_ref: $('#cap-ref').value.trim()});
      toast('已登记导出请求');
      nav('images', id);
    } catch (e) { toast(e.message); }
  };
  detailTabs([{label: '概览', indexes: [0, 1]},
              {label: '版本', indexes: [2, 3]},
              {label: '凭据', indexes: [4]},
              {label: '导出', indexes: [5]}]);
}

function knLabel(doc) {
  return (doc.base_name ? doc.base_name + ' / ' : '') + doc.title;
}
const knReadFile = file => new Promise((resolve, reject) => {
  const reader = new FileReader();
  reader.onload = () => resolve(String(reader.result).split(',')[1] || '');
  reader.onerror = reject;
  reader.readAsDataURL(file);
});

async function renderKnowledge() {
  setCrumb('知识库');
  const [basesResp, models] = await Promise.all([
    get('/api/knowledge/bases'), get('/api/model-connections'),
  ]);
  const bases = basesResp.items || [];
  const embeddings = (models.items || []).filter(m => m.model_kind === 'embedding' && m.state === 'ACTIVE');
  view.innerHTML = pageHead('知识库', '文档按知识库组织，上传后解析、分块并建立索引；可在页面做检索调试。', '') +
    `<div class="card"><h2>新建知识库</h2><div class="formgrid">
       <div class="field"><label>名称</label><input class="input" id="kb-name" placeholder="产品手册"></div>
       <div class="field"><label>向量模型</label><select class="select" id="kb-embedding"><option value="">平台默认 BGE</option>${embeddings.map(m => `<option value="${esc(m.id)}">${esc(m.name)}</option>`).join('')}</select></div>
       <div class="field"><label>分块大小</label><input class="input" id="kb-size" type="number" min="200" max="4000" value="800"></div>
       <div class="field"><label>分块重叠</label><input class="input" id="kb-overlap" type="number" min="0" max="500" value="100"></div>
       <div class="field"><label>&nbsp;</label><button class="btn primary" id="kb-create">创建知识库</button></div>
     </div></div>
     <div class="card"><h2>知识库</h2>${bases.length ? `<table class="table"><thead><tr><th>名称</th><th>文档</th><th>大小</th><th>分块</th><th>向量模型</th><th>状态</th><th></th></tr></thead><tbody>${bases.map(b => `<tr><td><b>${esc(b.name)}</b></td><td>${b.documents}</td><td>${fmtBytes(b.bytes)}</td><td>${b.chunk_size} / ${b.chunk_overlap}</td><td>${esc(b.embedding_connection_id ? '自定义' : '平台默认 BGE')}</td><td>${statusBadge(b.state)}</td><td><button class="btn small" data-kb-open="${b.id}">打开</button></td></tr>`).join('')}</tbody></table>` : empty('还没有知识库。先创建，再上传 PDF / DOCX / Markdown / HTML / TXT。')}</div>`;
  $('#kb-create').onclick = async () => {
    try {
      const base = await post('/api/knowledge/bases', {
        name: $('#kb-name').value.trim(),
        embedding_connection_id: $('#kb-embedding').value || null,
        chunk_size: Number($('#kb-size').value || 800),
        chunk_overlap: Number($('#kb-overlap').value || 100),
      });
      closeModal(); toast('知识库已创建');
      nav('knowledge', base.id);
    } catch (e) { toast(e.message); }
  };
  $$('[data-kb-open]').forEach(b => b.onclick = () => nav('knowledge', b.dataset.kbOpen));
}

async function renderKnowledgeBase(id) {
  setCrumb('知识库');
  const [base, docsResp, models] = await Promise.all([
    get('/api/knowledge/bases/' + id), get('/api/knowledge?base_id=' + id),
    get('/api/model-connections'),
  ]);
  const docs = docsResp.items || [];
  const embeddings = (models.items || []).filter(m => m.model_kind === 'embedding' && m.state === 'ACTIVE');
  view.innerHTML = pageHead(base.name, '知识库文档与检索调试',
      `<button class="btn" id="kb-back">返回列表</button>${base.documents ? '' : `<button class="btn danger" id="kb-delete">删除知识库</button>`}`) +
    `<div class="card"><h2>配置</h2><div class="formgrid">
      <div class="field"><label>向量模型</label><select class="select" id="kbc-embedding">${embeddings.map(m => `<option value="${esc(m.id)}" ${m.id === base.embedding_connection_id ? 'selected' : ''}>${esc(m.name)}</option>`).join('')}<option value="__none" ${base.embedding_connection_id ? '' : 'selected'}>平台默认 BGE</option></select></div>
      <div class="field"><label>分块大小</label><input class="input" id="kbc-size" type="number" min="200" max="4000" value="${base.chunk_size}"></div>
      <div class="field"><label>分块重叠</label><input class="input" id="kbc-overlap" type="number" min="0" max="500" value="${base.chunk_overlap}"></div>
      <div class="field"><label>&nbsp;</label><button class="btn" id="kbc-save">保存配置</button></div>
    </div><div class="small muted" style="margin-top:8px">配置只影响之后上传的新版本；已有版本按各自的分块参数保留。文档 ${base.documents} 个，${fmtBytes(base.bytes)}。</div></div>
    <div class="card"><h2>上传文档</h2><div class="row"><input type="file" id="kn-file" accept=".pdf,.docx,.md,.markdown,.html,.htm,.txt"><button class="btn primary" id="kn-upload">上传并解析</button></div>
      <div class="small muted" style="margin-top:8px">支持 PDF（文本层，扫描件暂不支持）、DOCX、Markdown、HTML、TXT，单文件 ≤10 MiB。上传后异步分块与建立索引。</div></div>
    <div class="card"><h2>文档</h2>${docs.length ? `<table class="table"><thead><tr><th>文档</th><th>类型</th><th>大小</th><th>版本</th><th>处理</th><th>分块</th><th></th></tr></thead><tbody>${docs.map(d => { const total = Number(d.ingestion_total_chunks || 0); const done = Number(d.ingestion_progress_chunks || 0); const pct = total ? Math.min(100, Math.round(done * 100 / total)) : 0; const progress = d.ingestion_state === 'RUNNING' && total ? `<div class="small muted" style="margin-top:4px">${done}/${total} 块</div><div style="width:110px;height:6px;background:#e5e7eb;border-radius:3px;overflow:hidden;margin-top:3px" role="progressbar" aria-valuemin="0" aria-valuemax="${total}" aria-valuenow="${done}"><div style="width:${pct}%;height:100%;background:var(--brand,#e60012);transition:width .3s"></div></div>` : ''; return `<tr><td><b>${esc(d.original_name || d.title)}</b></td><td>${esc(d.source_type || 'text')}</td><td>${fmtBytes(d.bytes)}</td><td>v${d.version_seq || d.revision || '?'}</td><td>${d.ingestion_state ? statusBadge(d.ingestion_state) : '<span class="small muted">-</span>'}${progress}${d.ingestion_error ? `<div class="small muted">${esc(String(d.ingestion_error).slice(0, 60))}</div>` : ''}</td><td>${d.chunk_count ?? '-'}</td><td><div class="actions"><button class="btn small" data-kn-chunks="${d.id}">分块</button><button class="btn small" data-kn-source="${d.id}">原文</button><button class="btn small" data-kn-replace="${d.id}">新版本</button>${d.ingestion_state === 'FAILED' ? `<button class="btn small" data-kn-retry="${d.id}">重试</button>` : ''}<button class="btn small danger" data-kn-lifecycle="${d.id}">删除</button></div></td></tr>`; }).join('')}</tbody></table>` : empty('还没有文档。上传后在这里查看解析和分块状态。')}</div>
    <div class="card"><h2>检索调试</h2><div class="row"><input class="input" id="kn-query" placeholder="输入问题，查看命中分块与分数" style="max-width:420px"><button class="btn primary" id="kn-search">检索</button></div><div id="kn-results" class="small muted" style="margin-top:10px"></div></div>
    <input type="file" id="kn-replace-file" accept=".pdf,.docx,.md,.markdown,.html,.htm,.txt" hidden>`;
  const goKnowledgeTab = tab => nav('knowledge', id, tab ? {tab} : {});
  $('#kb-back').onclick = () => nav('knowledge');
  if ($('#kb-delete')) $('#kb-delete').onclick = async () => {
    try { await post(`/api/knowledge/bases/${id}/delete`, {}); toast('知识库已删除'); nav('knowledge'); }
    catch (e) { toast(e.message); }
  };
  $('#kbc-save').onclick = async () => {
    try {
      const embedding = $('#kbc-embedding').value;
      await post(`/api/knowledge/bases/${id}`, {
        chunk_size: Number($('#kbc-size').value), chunk_overlap: Number($('#kbc-overlap').value),
        embedding_connection_id: embedding === '__none' ? null : (embedding || null),
      });
      toast('配置已保存'); goKnowledgeTab('配置');
    } catch (e) { toast(e.message); }
  };
  $('#kn-upload').onclick = async () => {
    const file = $('#kn-file').files[0];
    if (!file) return toast('请选择文件');
    try {
      const content_b64 = await knReadFile(file);
      const result = await post(`/api/knowledge/bases/${id}/documents`, {
        name: file.name, mime: file.type, content_b64}, 120000);
      toast(`已上传，提取 ${result.chars} 字`);
      goKnowledgeTab('文档');
    } catch (e) { toast(e.message); }
  };
  $$('[data-kn-chunks]').forEach(b => b.onclick = async () => {
    try {
      const [detail, chunks] = await Promise.all([
        get('/api/knowledge/' + b.dataset.knChunks),
        get('/api/knowledge/' + b.dataset.knChunks + '/chunks'),
      ]);
      const items = chunks.items || [];
      const version = (detail.versions || [])[0] || {};
      modal('分块预览 · ' + (detail.original_name || detail.title),
        `<div class="small muted">版本 v${version.seq || '?'} · ${esc(version.parser || '')} · ${items.length} 块</div>` +
        (items.length ? `<ol style="margin-top:10px;padding-left:20px;max-height:420px;overflow:auto">${items.map(c => `<li style="margin-bottom:8px"><div class="small muted">#${c.seq} · ${c.end_offset - c.start_offset} 字符</div><pre class="codebox" style="white-space:pre-wrap;margin-top:4px">${esc(c.text)}</pre></li>`).join('')}</ol>` : '<div class="small muted" style="margin-top:10px">尚未生成分块；等待索引完成或点击重试。</div>'));
    } catch (e) { toast(e.message); }
  });
  $$('[data-kn-source]').forEach(b => b.onclick = async () => {
    try {
      const r = await fetch(`/api/knowledge/${b.dataset.knSource}/source`, {headers: {Authorization: 'Bearer ' + TOKEN}});
      if (!r.ok) throw new Error('原文不可用');
      const blob = await r.blob();
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = 'knowledge-source';
      a.click();
    } catch (e) { toast(e.message); }
  });
  const replaceFile = $('#kn-replace-file');
  $$('[data-kn-replace]').forEach(b => b.onclick = () => {
    replaceFile.dataset.doc = b.dataset.knReplace;
    replaceFile.value = '';
    replaceFile.click();
  });
  replaceFile.onchange = async () => {
    const file = replaceFile.files[0];
    const docId = replaceFile.dataset.doc;
    if (!file || !docId) return;
    try {
      const content_b64 = await knReadFile(file);
      await post(`/api/knowledge/${docId}/upload`, {
        name: file.name, mime: file.type, content_b64}, 120000);
      toast('已上传新版本'); goKnowledgeTab('文档');
    } catch (e) { toast(e.message); }
  };
  $$('[data-kn-retry]').forEach(b => b.onclick = async () => {
    try { await post(`/api/knowledge/${b.dataset.knRetry}/reingest`, {}); toast('已重新排队'); goKnowledgeTab('文档'); }
    catch (e) { toast(e.message); }
  });
  $$('[data-kn-lifecycle]').forEach(b => b.onclick = async () => {
    try {
      await post(`/api/knowledge/${b.dataset.knLifecycle}/lifecycle`, {action: 'offline'});
      await post(`/api/knowledge/${b.dataset.knLifecycle}/lifecycle`, {action: 'delete'});
      toast('已删除'); goKnowledgeTab('文档');
    } catch (e) { toast(e.message); }
  });
  $('#kn-search').onclick = async () => {
    const query = $('#kn-query').value.trim();
    if (!query) return toast('请输入检索问题');
    try {
      const r = await post('/api/knowledge/search', {query, base_ids: [id], limit: 5});
      const items = r.items || [];
      $('#kn-results').innerHTML = items.length
        ? items.map(hit => `<div class="listrow"><div><b>${esc(hit.title)}</b> <span class="small muted">v${hit.version_seq} · 第 ${hit.paragraph} 段 · 分数 ${hit.score}</span><span>${esc(hit.excerpt)}</span></div></div>`).join('')
        : '<span class="small muted">没有命中；确认文档已索引完成。</span>';
    } catch (e) { $('#kn-results').textContent = e.message; }
  };
  detailTabs([{label: '配置', indexes: [0]},
              {label: '文档', indexes: [1, 2, 4]},
              {label: '检索调试', indexes: [3]}]);
  if (docs.some(d => d.ingestion_state === 'RUNNING')) {
    if (knowledgePoll) clearTimeout(knowledgePoll);
    knowledgePoll = setTimeout(() => {
      const cur = activeRoute();
      if (cur.route === 'knowledge' && cur.param === id) renderKnowledgeBase(id);
    }, 2000);
  }
}

async function skillFilesFromInput(input) {
  const files = [];
  for (const file of Array.from(input.files || [])) {
    const content_b64 = await knReadFile(file);
    files.push({path: file.name, content_b64});
  }
  return files;
}

function sandboxTemplateLabel(t) { return ({aio:'AIO 一体化', code:'Code', browser:'Browser', custom:'自定义镜像'}[t] || t || '-'); }

async function renderSandboxServices() {
  setCrumb('沙箱服务');
  const [data, templates] = await Promise.all([
    get('/api/sandbox-services'), get('/api/sandbox-templates').catch(() => ({items: []}))
  ]);
  const items = data.items || [];
  const cats = (templates.items || []).filter(t => ['aio','code','browser'].some(k => t.id === 'builtin-' + k + '-sandbox'));
  view.innerHTML = pageHead('沙箱服务', '用户自建沙箱服务；平台提供 AIO / Code / Browser 模板，也可选择自定义镜像。服务拥有不可变版本与沙箱工具。',
    '<button class="btn primary" id="sandbox-create">新建沙箱服务</button>') +
    `<div class="card">${items.length ? `<table class="table"><thead><tr><th>服务</th><th>模板</th><th>版本</th><th>执行</th><th>状态</th><th>创建</th><th></th></tr></thead><tbody>${items.map(x => `<tr><td><b>${esc(x.name)}</b></td><td>${esc(sandboxTemplateLabel(x.template))}</td><td>v${x.latest_seq}</td><td>${x.template === 'code' || x.template === 'browser' ? '<span class="badge ok">可执行（下一步接入绑定）</span>' : '<span class="badge gray">仅定义</span>'}</td><td>${statusBadge(x.state)}</td><td>${new Date(x.created_at).toLocaleString()}</td><td><button class="btn small" data-sandbox-open="${esc(x.id)}">详情</button></td></tr>`).join('')}</tbody></table>` : empty('还没有沙箱服务。从模板或自定义镜像创建。')}</div>
     <div class="card"><h2>平台模板</h2><div class="small muted">模板是创建输入，不是服务本身；服务创建后拥有自己的不可变版本。</div><div class="grid g3" style="margin-top:12px">${cats.map(t => `<div class="listrow"><div><b>${esc(sandboxTemplateLabel(t.id.replace('builtin-','').replace('-sandbox','')))}</b><span>${esc(t.description || '')}</span><span class="small muted">${(t.versions || []).length} 个模板版本</span></div></div>`).join('') || '<div class="small muted">平台模板未加载。</div>'}</div></div>`;
  $('#sandbox-create').onclick = () => {
    modal('新建沙箱服务', `<div class="formgrid"><div class="field"><label for="sandbox-name">名称</label><input class="input" id="sandbox-name" maxlength="120" required></div><div class="field"><label for="sandbox-template">模板</label><select class="select" id="sandbox-template"><option value="aio">AIO 一体化</option><option value="code">Code</option><option value="browser">Browser</option><option value="custom">自定义镜像</option></select></div><div class="field" id="sandbox-image-field" style="display:none"><label for="sandbox-image">镜像</label><input class="input" id="sandbox-image" placeholder="registry.example.com/sandbox:tag"></div><div class="small muted" id="sandbox-custom-hint" style="display:none;grid-column:1/-1">自定义镜像需实现 Code Tool 协议：监听 8099，提供 /health、/execute、/files，使用 AGENTONE_TOOL_TOKEN 鉴权；首批暴露 code_run。</div></div>`, '<button class="btn primary" id="sandbox-create-confirm">创建</button>');
    $('#sandbox-template').onchange = () => {
      const custom = $('#sandbox-template').value === 'custom';
      $('#sandbox-image-field').style.display = custom ? '' : 'none';
      $('#sandbox-custom-hint').style.display = custom ? '' : 'none';
    };
    $('#sandbox-create-confirm').onclick = async () => {
      const name = $('#sandbox-name').value.trim(), template = $('#sandbox-template').value;
      if (!name) return toast('请输入名称');
      const image = $('#sandbox-image').value.trim();
      if (template === 'custom' && !image) return toast('自定义镜像必须填写镜像');
      try {
        const svc = await post('/api/sandbox-services', {name, template, image: image || null});
        closeModal(); toast('沙箱服务已创建'); nav('sandbox-services', svc.id);
      } catch (e) { toast(e.message); }
    };
  };
  $$('[data-sandbox-open]').forEach(b => b.onclick = () => nav('sandbox-services', b.dataset.sandboxOpen));
}

async function renderSandboxService(id) {
  setCrumb('沙箱服务');
  const svc = await get('/api/sandbox-services/' + id);
  view.innerHTML = pageHead(svc.name, '沙箱服务的不可变版本与暴露工具；发布后可被 Agent 能力绑定选择。',
    `<button class="btn" id="sandbox-back">返回列表</button><button class="btn" id="sandbox-version">新增版本</button>`) +
    `<div class="stats"><div class="stat"><span>模板</span><b class="small" style="font-size:13px">${esc(sandboxTemplateLabel(svc.template))}</b><small>创建输入</small></div><div class="stat"><span>版本</span><b>${svc.versions.length}</b><small>不可变</small></div><div class="stat"><span>状态</span><b class="small" style="font-size:13px">${esc(svc.state)}</b><small>服务生命周期</small></div><div class="stat"><span>执行接入</span><b class="small" style="font-size:13px">${svc.versions[0]?.execution_enabled ? '待绑定' : '仅定义'}</b><small>下一步</small></div></div>
     <div class="card"><h2>版本</h2>${svc.versions.length ? `<table class="table"><thead><tr><th>版本</th><th>镜像</th><th>工具</th><th>执行</th><th>状态</th><th>创建</th><th></th></tr></thead><tbody>${svc.versions.map(v => `<tr><td>v${v.seq}</td><td class="mono">${esc((v.image || '-').slice(0,80))}</td><td>${(v.tools || []).map(t => `<span class="tag">${esc(t)}</span>`).join(' ') || '-'}</td><td>${v.execution_enabled ? '可执行' : '仅定义'}</td><td>${statusBadge(v.state)}</td><td>${new Date(v.created_at).toLocaleString()}</td><td>${v.state === 'DRAFT' ? `<button class="btn small primary" data-sandbox-publish="${esc(v.id)}">发布</button>` : ''}</td></tr>`).join('')}</tbody></table>` : empty('还没有版本。')}</div>
     <div class="card" style="margin-top:16px"><h2>生命周期</h2><div class="row"><button class="btn ${svc.state === 'ACTIVE' ? 'danger' : 'primary'}" id="sandbox-lifecycle">${svc.state === 'ACTIVE' ? '下线' : '恢复'}</button></div><div class="small muted" style="margin-top:8px">下线阻止新版本/绑定；已有运行资源另行排空。</div></div>`;
  $('#sandbox-back').onclick = () => nav('sandbox-services');
  $$('[data-sandbox-publish]').forEach(b => b.onclick = async () => {
    try { await post(`/api/sandbox-services/${id}/versions/${b.dataset.sandboxPublish}/publish`, {}); toast('版本已发布，可被 Agent 选择'); await renderSandboxService(id); }
    catch (e) { toast(e.message); }
  });
  $('#sandbox-version').onclick = async () => {
    try { await post('/api/sandbox-services/' + id + '/versions', {}); toast('已新增不可变版本'); await renderSandboxService(id); }
    catch (e) { toast(e.message); }
  };
  $('#sandbox-lifecycle').onclick = async () => {
    try { await post('/api/sandbox-services/' + id + '/lifecycle', {action: svc.state === 'ACTIVE' ? 'offline' : 'restore', expected_state: svc.state}); toast('状态已更新'); await renderSandboxService(id); }
    catch (e) { toast(e.message); }
  };
}

async function renderTools() {
  setCrumb('工具中心');
  const [data, templateData] = await Promise.all([get('/api/tools'), get('/api/sandbox-templates').catch(e => ({error:e.message,items:[]}))]);
  const allTools = data.items || [];
  const tools = allTools.filter(t => t.source !== 'mcp');
  view.innerHTML = pageHead('工具中心', '管理工具定义、固定版本与执行策略。内置工具可执行，自定义工具目前仅登记定义。', '') +
    `<div class="card"><h2>新建工具定义</h2><div class="formgrid">
       <div class="field"><label>名称</label><input class="input" id="tool-name" placeholder="expense-api"></div>
       <div class="field"><label>说明</label><input class="input" id="tool-desc" placeholder="一句话用途"></div>
       <div class="field"><label>&nbsp;</label><button class="btn primary" id="tool-create">创建工具定义</button></div>
     </div><div class="small muted" style="margin-top:8px">内置 Code/Browser 版本由平台维护，不能在此修改镜像或命令。</div></div>
     <div class="card"><h2>工具</h2>${tools.length ? `<table class="table"><thead><tr><th>名称</th><th>范围</th><th>版本</th><th>状态</th><th></th></tr></thead><tbody>${tools.map(t => `<tr><td><b>${esc(t.name)}</b><div class="tiny muted">${esc(t.description || '')}</div></td><td>${t.scope === 'builtin' ? '平台内置 · 可执行' : t.source === 'mcp' ? '外部 MCP · 远程' : '自定义 · 仅定义'}</td><td>${t.version_count}</td><td>${statusBadge(t.state)}</td><td><button class="btn small" data-tool-open="${t.id}">详情</button>${componentActions('tools', t)}</td></tr>`).join('')}</tbody></table>` : empty('还没有工具。')}</div>`;
  const remoteGroups = new Map();
  allTools.filter(t=>t.source==='mcp').forEach(t=>{const key=t.source_ref; if(!remoteGroups.has(key))remoteGroups.set(key,[]);remoteGroups.get(key).push(t)});
  remoteGroups.forEach(items=>{
    const group=document.createElement('details');group.className='card remote-tool-group';group.open=true;
    group.innerHTML=`<summary><b>外部 MCP · ${esc(items[0].source_name || items[0].source_ref)}</b><span class="small muted">${items.length} 个工具 · 源目录只读投影</span></summary><table class="table"><thead><tr><th>工具</th><th>版本数</th><th>状态</th><th>操作</th></tr></thead><tbody>${items.map(t=>`<tr><td><b>${esc(t.name)}</b><div class="small muted">${esc(t.description)}</div></td><td>${t.version_count}</td><td>${statusBadge(t.state)}</td><td><button class="btn small" data-tool-open="${esc(t.id)}">详情与调用统计</button></td></tr>`).join('')}</tbody></table>`;
    view.append(group);
  });
  const templatePanel = document.createElement('section');
  templatePanel.className = 'card template-panel';
  templatePanel.innerHTML = `<div class="row between"><h2>内置沙箱模板</h2><span class="badge gray">容量配置尚未执行</span></div><p class="small muted">模板描述工具的隔离环境；模板本身不占用运行实例。已建立的工具会话固定原模板版本。</p>${templateData.error ? `<div class="notice warn">模板读取失败：${esc(templateData.error)}</div>` : (templateData.items || []).length ? `<table class="table"><thead><tr><th>模板 / 版本</th><th>执行环境</th><th>容量配置</th><th>状态</th><th>操作</th></tr></thead><tbody>${templateData.items.map(t => { const v=t.versions?.[0] || {}, policy=t.capacity_policy || {}; return `<tr><td><b>${esc(t.name)}</b><div class="tiny muted">${t.versions?.length || 0} 个不可变版本 · 当前 v${v.seq || '-'}</div></td><td>${runtimeLabel(v.runtime_kind)}<div class="tiny muted">${esc(v.resource_profile?.memory_limit || '-')} · CPU ${esc(v.resource_profile?.cpu_limit || '-')}</div></td><td>最小空闲 ${policy.min_idle ?? 0} / 最大 ${policy.max_instances ?? 0}<div class="tiny muted">${policy.prewarm_enabled?'已配置预热':'未配置预热'} · 未生效</div></td><td>${statusBadge(t.state)}<div class="tiny muted">${t.execution_enabled?'模板策略已启用':'执行使用兼容路径'}</div></td><td><div class="actions"><button class="btn small" data-template-detail="${esc(t.id)}">版本详情</button>${ME?.role==='admin'?`<button class="btn small" data-template-capacity="${esc(t.id)}">配置容量</button><button class="btn small" data-template-state="${esc(t.id)}" data-action="${t.state==='ACTIVE'?'offline':'restore'}">${t.state==='ACTIVE'?'下线':'恢复'}</button>`:''}</div></td></tr>`; }).join('')}</tbody></table>` : empty('尚未配置内置沙箱模板。')}`;
  view.append(templatePanel);
  $$('[data-template-detail]').forEach(b => b.onclick = () => {
    const t=templateData.items.find(x=>x.id===b.dataset.templateDetail);
    modal(t.name, `<p class="form-intro">版本内容不可修改；变更需新增版本。执行环境与实际运行会话分别管理。</p>${t.versions.map(v=>`<section class="template-version"><h3>v${v.seq} · ${esc(v.tool_kind)}</h3><dl class="resource-properties"><dt>镜像</dt><dd class="mono">${esc(v.image)}</dd><dt>运行类型</dt><dd>${runtimeLabel(v.runtime_kind)}</dd><dt>资源</dt><dd>${esc(JSON.stringify(v.resource_profile))}</dd><dt>网络</dt><dd>${v.tool_kind==='code'?'无出网':esc(JSON.stringify(v.network_policy))+'（同时受平台允许列表限制）'}</dd><dt>空闲回收</dt><dd>${v.idle_ttl_seconds ? v.idle_ttl_seconds+' 秒':'沿用当前默认，无新增空闲期限'}</dd><dt>摘要</dt><dd class="mono">${esc(v.checksum)}</dd></dl></section>`).join('')}`);
  });
  $$('[data-template-capacity]').forEach(b => b.onclick = () => {
    const t=templateData.items.find(x=>x.id===b.dataset.templateCapacity),policy=t.capacity_policy || {};
    modal('配置模板容量', `<div class="notice warn">仅保存配置，当前版本不驱动预热或扩缩，不会创建运行实例。</div><div class="formgrid" style="margin-top:20px"><div class="field"><label for="template-min">最小空闲实例</label><input class="input" id="template-min" type="number" min="0" max="1000" value="${policy.min_idle || 0}" required></div><div class="field"><label for="template-max">最大实例数</label><input class="input" id="template-max" type="number" min="0" max="1000" value="${policy.max_instances || 0}" required></div><div class="field"><label><input type="checkbox" id="template-prewarm" ${policy.prewarm_enabled?'checked':''}> 保存预热配置</label></div></div>`, '<button class="btn primary" id="template-save">保存配置</button>');
    $('#template-save').onclick=async()=>{
      const lo=$('#template-min'),hi=$('#template-max');
      if (!lo.reportValidity() || !hi.reportValidity()) return;
      if (Number(lo.value)>Number(hi.value)) return toast('最小空闲不能大于最大实例数');
      const button=$('#template-save');button.disabled=true;
      try{await post(`/api/sandbox-templates/${t.id}/capacity`,{expected_revision:t.capacity_revision,capacity_policy:{min_idle:Number(lo.value),max_instances:Number(hi.value),prewarm_enabled:$('#template-prewarm').checked}});closeModal();toast('容量配置已保存，尚未执行');await renderTools();attachTableTools();enhanceResourceForms();}catch(e){toast(e.message)}finally{button.disabled=false}
    };
  });
  $$('[data-template-state]').forEach(b=>b.onclick=async()=>{
    try{
      const t=templateData.items.find(x=>x.id===b.dataset.templateState),action=b.dataset.action;
      const impact=await get(`/api/sandbox-templates/${t.id}/impact`);
      modal(`${action==='offline'?'下线':'恢复'}模板`, `<p>模板：${esc(t.name)}</p><p>共有 ${impact.reference_count} 个工具版本或会话引用。正常下线仅阻止新绑定，已有会话继续排空。</p>`, '<button class="btn primary" id="template-transition">确认</button>');
      $('#template-transition').onclick=async()=>{const button=$('#template-transition');button.disabled=true;try{await post(`/api/sandbox-templates/${t.id}/lifecycle`,{action});closeModal();await renderTools();attachTableTools();enhanceResourceForms();}catch(e){toast(e.message)}finally{button.disabled=false}};
    }catch(e){toast(e.message)}
  });
  $('#tool-create').onclick = async () => {
    try {
      const tool = await post('/api/tools', {name: $('#tool-name').value.trim(),
                                             description: $('#tool-desc').value.trim()});
      closeModal(); toast('工具定义已创建，尚无执行版本');
      nav('tools', tool.id);
    } catch (e) { toast(e.message); }
  };
  bindComponentActions(async () => { await renderTools(); attachTableTools(); enhanceResourceForms(); });
  $$('[data-tool-open]').forEach(b => b.onclick = () => nav('tools', b.dataset.toolOpen));
}

async function renderTool(id) {
  setCrumb('工具中心');
  const [tool, versionsResp, stats, templateData] = await Promise.all([
    get('/api/tools/' + id), get('/api/tools/' + id + '/versions'),
    get('/api/tools/' + id + '/stats?days=7')
      .catch(e => ({error:e.message,summary: {}, versions: [], recent: []})),
    get('/api/sandbox-templates').catch(e=>({error:e.message,items:[]}))]);
  const versions = versionsResp.items || [];
  const builtin = tool.scope === 'builtin' || tool.source === 'mcp';
  const s = stats.summary || {};
  const recentCalls = stats.recent || [];
  const fmtMs = n => (n === null || n === undefined || n === '') ? '-'
    : (n >= 1000 ? (n / 1000).toFixed(2) + 's' : Math.round(n) + 'ms');
  const fmtRate = n => (n === null || n === undefined) ? '-' : (n * 100).toFixed(1) + '%';
  view.innerHTML = pageHead(tool.name, tool.description || '工具定义与不可变版本',
    `<button class="btn" id="tool-back">返回列表</button>`) +
    `<div class="card"><h2>版本</h2><div class="small muted">${builtin ? '平台内置工具；版本由平台镜像与命令固定。' : '自定义工具版本；执行运行时在 v57 接入。'}</div>
      ${versions.length ? `<table class="table" style="margin-top:12px"><thead><tr><th>版本</th><th>模式</th><th>类型</th><th>镜像</th><th>超时</th><th>环境 / 来源</th><th>审批</th><th>状态</th></tr></thead><tbody>${versions.map(v => `<tr><td>v${v.seq}</td><td>${esc(v.execution_mode)}</td><td>${esc(v.tool_kind || '-')}</td><td class="mono">${esc((v.image || '-').split('/').pop())}</td><td>${v.timeout_seconds}s</td><td>${esc(v.sandbox_template_version_id || (v.server_id ? 'MCP · ' + v.remote_name : '兼容配置'))}</td><td>${v.approval_required ? '需要' : '否'}</td><td>${statusBadge(v.state)}</td></tr>`).join('')}</tbody></table>` : empty('还没有版本。')}</div>
     <div class="card"><h2>调用统计（近 7 天）</h2>
       <div class="stats">
         <div class="stat"><span>调用次数</span><b>${s.invocations ?? 0}</b><small>成功 ${s.succeeded ?? 0} · 失败 ${s.failed ?? 0}${s.running ? ` · 运行中 ${s.running}` : ''}</small></div>
         <div class="stat"><span>成功率</span><b>${fmtRate(s.success_rate)}</b><small>按已结束调用计算</small></div>
         <div class="stat"><span>P50 耗时</span><b>${fmtMs((s.duration_ms || {}).p50)}</b><small>P95 ${fmtMs((s.duration_ms || {}).p95)}</small></div>
         <div class="stat"><span>最近调用</span><b>${s.last_invocation_at ? new Date(s.last_invocation_at).toLocaleDateString() : '-'}</b><small>${s.last_invocation_at ? new Date(s.last_invocation_at).toLocaleTimeString() : '暂无'}</small></div>
       </div>
       ${recentCalls.length ? `<table class="table"><thead><tr><th>状态</th><th>工具版本</th><th>Turn</th><th>产物</th><th>时间</th></tr></thead><tbody>${recentCalls.map(r => `<tr><td>${statusBadge(r.state)}</td><td class="mono">${esc((r.tool_version_id || '-').slice(0, 16))}</td><td class="mono">${esc((r.turn_id || '-').slice(0, 8))}</td><td>${r.outputs}</td><td>${new Date(r.created_at).toLocaleString()}</td></tr>`).join('')}</tbody></table>` : '<div class="small muted">近期没有托管工具调用；远程 MCP 调用记录见审计与执行详情。</div>'}
     </div>
     ${builtin ? '' : `<div class="card"><h2>新增版本</h2><div class="formgrid">
       <div class="field"><label>执行模式</label><select class="select" id="tv-mode"><option value="managed">managed</option><option value="inline">inline</option><option value="remote">remote</option></select></div>
       <div class="field"><label for="tv-kind">工具类型</label><input class="input" id="tv-kind" value="custom" readonly><span class="hint">当前仅登记定义，不会创建执行环境。</span></div>
       <div class="field"><label for="tv-template">沙箱模板版本</label><select class="select" id="tv-template"><option value="">兼容配置（不绑定模板）</option>${(templateData.items || []).filter(t=>t.state==='ACTIVE').map(t=>`<optgroup label="${esc(t.name)}">${(t.versions||[]).filter(v=>v.state==='ACTIVE').map(v=>`<option value="${esc(v.id)}">v${v.seq} · ${runtimeLabel(v.runtime_kind)}</option>`).join('')}</optgroup>`).join('')}</select><span class="hint">仅 managed 可绑定；模板引用不会赋予自定义工具执行权限。</span>${templateData.error?`<span class="hint">模板读取失败：${esc(templateData.error)}</span>`:''}</div>
       <div class="field"><label>镜像（兼容字段，可选）</label><input class="input" id="tv-image"></div>
       <div class="field"><label>超时（秒）</label><input class="input" id="tv-timeout" type="number" min="3" max="3600" value="60"></div>
       <div class="field"><label>空闲 TTL（秒）</label><input class="input" id="tv-ttl" type="number" min="0" max="86400" value="0"></div>
       <div class="field"><label>&nbsp;</label><button class="btn primary" id="tv-create">新增版本</button></div>
     </div></div>`}`;
  if (stats.error) { const note=document.createElement('div'); note.className='notice warn'; note.textContent='调用统计读取失败：'+stats.error; view.querySelector('.pagehead').after(note); }
  if (tool.source === 'mcp') { const note = document.createElement('div'); note.className='notice'; note.textContent='外部 MCP 工具是源目录的只读快照。目录变化需刷新并重新发布绑定；旧绑定未固定时保留兼容行为。'; view.querySelector('.pagehead').after(note); }
  $('#tool-back').onclick = () => nav('tools');
  if ($('#tv-mode')) $('#tv-mode').onchange = () => { const managed=$('#tv-mode').value==='managed'; $('#tv-template').disabled=!managed; if(!managed)$('#tv-template').value=''; };
  if ($('#tv-template')) $('#tv-template').onchange = () => { const pinned=!!$('#tv-template').value; $('#tv-image').disabled=pinned; $('#tv-ttl').disabled=pinned; };
  if ($('#tv-create')) $('#tv-create').onclick = async () => {
    try {
      await post('/api/tools/' + id + '/versions', {
        execution_mode: $('#tv-mode').value, tool_kind: $('#tv-kind').value.trim(),
        sandbox_template_version_id: $('#tv-template').value || null,
        image: $('#tv-image').value.trim() || null,
        timeout_seconds: Number($('#tv-timeout').value),
        idle_ttl_seconds: Number($('#tv-ttl').value),
        input_schema: {type: 'object', properties: {}},
        resource_profile: {}, network_policy: {}, approval_required: false});
      closeModal(); toast('版本已创建'); nav('tools', id);
    } catch (e) { toast(e.message); }
  };
}

async function renderSkills() {
  setCrumb('技能');
  const data = await get('/api/skills');
  const skills = data.items || [];
  view.innerHTML = pageHead('技能', '技能以不可变版本发布，包含指令、参数契约与随包资源；Agent 绑定固定版本。', '') +
    `<div class="card"><h2>新建技能</h2><div class="formgrid">
       <div class="field"><label>名称</label><input class="input" id="sk-name" placeholder="expense-audit"></div>
       <div class="field"><label>说明</label><input class="input" id="sk-desc" placeholder="一句话说明用途"></div>
       <div class="field"><label>&nbsp;</label><button class="btn primary" id="sk-create">创建并发布 v1</button></div>
     </div>
     <div class="field" style="margin-top:8px"><label>指令（SKILL.md）</label><textarea class="textarea" id="sk-instructions" placeholder="写清步骤、约束和输出格式"></textarea></div>
     <div class="row" style="margin-top:10px"><input type="file" id="sk-files" multiple><span class="small muted">可选随包文件（≤50 个，合计 ≤5 MiB）</span><button class="btn" id="sk-import">导入 ZIP 包</button><input type="file" id="sk-zip" accept=".zip" hidden></div></div>
     <div class="card"><h2>技能</h2>${skills.length ? `<table class="table"><thead><tr><th>名称</th><th>说明</th><th>修订</th><th>状态</th><th></th></tr></thead><tbody>${skills.map(s => `<tr><td><b>${esc(s.name)}</b></td><td>${esc(s.description || '-')}</td><td>r${s.revision}</td><td>${statusBadge(s.state)}</td><td><div class="actions"><button class="btn small" data-sk-open="${s.id}">打开</button>${lifecycleActions('skills', s)}</div></td></tr>`).join('')}</tbody></table>` : empty('还没有技能。创建 v1 或导入 ZIP 包。')}</div>`;
  $('#sk-create').onclick = async () => {
    try {
      const files = await skillFilesFromInput($('#sk-files'));
      const result = await post('/api/skills/package', {
        name: $('#sk-name').value.trim(),
        description: $('#sk-desc').value.trim(),
        instructions: $('#sk-instructions').value,
        parameters: {},
        files,
      }, 120000);
      closeModal(); toast('技能已创建');
      nav('skills', result.id);
    } catch (e) { toast(e.message); }
  };
  $('#sk-import').onclick = () => $('#sk-zip').click();
  $('#sk-zip').onchange = async () => {
    const file = $('#sk-zip').files[0];
    if (!file) return;
    try {
      const content_b64 = await knReadFile(file);
      const result = await post('/api/skills/import', {content_b64, name: file.name.replace(/\.zip$/i, '')}, 120000);
      toast('已导入');
      nav('skills', result.id);
    } catch (e) { toast(e.message); }
  };
  $$('[data-sk-open]').forEach(b => b.onclick = () => nav('skills', b.dataset.skOpen));
  bindLifecycle(() => renderSkills());
}

async function renderSkill(id) {
  setCrumb('技能');
  const [skillsResp, versionsResp] = await Promise.all([
    get('/api/skills'), get(`/api/skills/${id}/versions`),
  ]);
  const skill = (skillsResp.items || []).find(s => s.id === id) || {};
  const versions = versionsResp.items || [];
  const active = skill.state === 'ACTIVE';
  const latest = versions[0];
  let latestDetail = null;
  if (latest) {
    try { latestDetail = await get(`/api/skills/${id}/versions/${latest.id}`); } catch (e) { latestDetail = null; }
  }
  view.innerHTML = pageHead(skill.name || '技能', skill.description || '指令、参数契约与随包资源',
      `<button class="btn" id="sk-back">返回列表</button>${lifecycleActions('skills', skill)}`) +
    (active ? `<div class="card"><h2>新版本</h2><div class="field"><label>指令（SKILL.md）</label><textarea class="textarea" id="skv-instructions">${esc(latestDetail?.instructions || '')}</textarea></div>
      <div class="field" style="margin-top:8px"><label>参数契约（JSON Schema）</label><textarea class="textarea" id="skv-parameters" style="min-height:90px">${esc(JSON.stringify(latestDetail?.parameters || {}, null, 2))}</textarea></div>
      <div class="row" style="margin-top:10px"><input type="file" id="skv-files" multiple><span class="small muted">随包文件可选</span><button class="btn primary" id="skv-create">发布新版本</button></div></div>`
      : '<div class="card"><div class="notice warn">技能已下线，不能发布新版本；恢复后才能继续编辑。</div></div>') +
     `<div class="card"><h2>版本</h2>${versions.length ? `<table class="table"><thead><tr><th>版本</th><th>说明</th><th>校验和</th><th>文件</th><th>大小</th><th>状态</th><th></th></tr></thead><tbody>${versions.map(v => `<tr><td>v${v.seq}</td><td>${esc(v.description || '-')}</td><td class="mono" title="${esc(v.checksum || '')}">${esc((v.checksum || '').slice(0, 12))}</td><td>${v.files}</td><td>${fmtBytes(v.bytes)}</td><td>${statusBadge(v.state)}</td><td><div class="actions"><button class="btn small" data-skv-detail="${v.id}">详情</button><button class="btn small" data-skv-test="${v.id}">测试</button>${v.seq > 1 ? `<button class="btn small" data-skv-diff="${v.id}" data-skv-seq="${v.seq}">对比</button>` : ''}<button class="btn small" data-skv-usage="${v.id}">使用方</button><button class="btn small" data-skv-export="${v.id}">导出</button></div></td></tr>`).join('')}</tbody></table>` : empty('还没有版本。')}</div>`;
  $('#sk-back').onclick = () => nav('skills');
  if ($('#skv-create')) $('#skv-create').onclick = async () => {
    let parameters = {};
    try { parameters = JSON.parse($('#skv-parameters').value || '{}'); }
    catch (e) { return toast('参数契约不是合法 JSON'); }
    try {
      const files = await skillFilesFromInput($('#skv-files'));
      await post(`/api/skills/${id}/versions/package`, {
        instructions: $('#skv-instructions').value,
        parameters, files,
      }, 120000);
      toast('新版本已发布');
      nav('skills', id);
    } catch (e) { toast(e.message); }
  };
  $$('[data-skv-detail]').forEach(b => b.onclick = async () => {
    try {
      const d = await get(`/api/skills/${id}/versions/${b.dataset.skvDetail}`);
      modal('版本详情 · v' + d.seq,
        `<dl class="kv"><dt>说明</dt><dd>${esc(d.description || '-')}</dd><dt>校验和</dt><dd class="mono">${esc(d.checksum || '-')}</dd><dt>文件</dt><dd>${d.files.map(f => `${esc(f.path)} (${fmtBytes(f.bytes)})`).join('<br>') || '-'}</dd><dt>参数契约</dt><dd><pre class="codebox">${esc(JSON.stringify(d.parameters, null, 2))}</pre></dd></dl><pre class="codebox" style="white-space:pre-wrap;margin-top:10px;max-height:300px;overflow:auto">${esc(d.instructions)}</pre>`);
    } catch (e) { toast(e.message); }
  });
  $$('[data-skv-test]').forEach(b => b.onclick = async () => {
    try {
      const d = await get(`/api/skills/${id}/versions/${b.dataset.skvTest}`);
      const sample = {};
      for (const [name, spec] of Object.entries(d.parameters?.properties || {})) {
        if (d.parameters?.required?.includes(name)) sample[name] = spec.type === 'number' || spec.type === 'integer' ? 0 : spec.type === 'boolean' ? false : '';
      }
      modal('测试参数校验 · v' + d.seq,
        `<div class="field"><label>参数（JSON）</label><textarea class="textarea" id="sk-test-params">${esc(JSON.stringify(sample, null, 2))}</textarea></div><div id="sk-test-result" class="small muted" style="margin-top:8px"></div>`,
        '<button class="btn primary" id="sk-test-run">校验</button>');
      $('#sk-test-run').onclick = async () => {
        try {
          const params = JSON.parse($('#sk-test-params').value || '{}');
          const r = await post(`/api/skills/${id}/versions/${b.dataset.skvTest}/test`, {parameters: params});
          $('#sk-test-result').innerHTML = r.ok
            ? `<span class="badge ok">通过</span> 参数符合契约；文件：${esc((r.files || []).join(', ') || '-')}`
            : `<span class="badge warn">未通过</span> ${r.errors.map(esc).join('；')}`;
        } catch (e) { $('#sk-test-result').textContent = e.message; }
      };
    } catch (e) { toast(e.message); }
  });
  $$('[data-skv-diff]').forEach(b => b.onclick = async () => {
    try {
      const d = await get(`/api/skills/${id}/versions/${b.dataset.skvDiff}/diff`);
      const files = [
        ...d.files_added.map(p => `新增 ${p}`),
        ...d.files_removed.map(p => `删除 ${p}`),
        ...d.files_changed.map(p => `变更 ${p}`),
      ];
      modal('对比 v' + d.from_seq + ' → 当前',
        `<pre class="codebox" style="white-space:pre-wrap;max-height:360px;overflow:auto">${esc((d.instructions || []).join('\n') || '指令无变化')}</pre><div class="small muted" style="margin-top:8px">${esc(files.join('；') || '文件无变化')}</div>`);
    } catch (e) { toast(e.message); }
  });
  $$('[data-skv-usage]').forEach(b => b.onclick = async () => {
    try {
      const r = await get(`/api/skills/${id}/usage?version_id=${b.dataset.skvUsage}`);
      modal('使用方', r.items.length ? `<table class="table"><thead><tr><th>类型</th><th>名称</th><th>时间</th></tr></thead><tbody>${r.items.map(x => `<tr><td>${esc(x.kind)}</td><td>${esc(x.name || x.id)}</td><td>${new Date(x.at).toLocaleString()}</td></tr>`).join('')}</tbody></table>` : '<div class="small muted">尚未被草稿、版本或服务引用。</div>');
    } catch (e) { toast(e.message); }
  });
  $$('[data-skv-export]').forEach(b => b.onclick = async () => {
    try {
      const r = await fetch(`/api/skills/${id}/versions/${b.dataset.skvExport}/export`, {headers: {Authorization: 'Bearer ' + TOKEN}});
      if (!r.ok) throw new Error('导出失败');
      const blob = await r.blob();
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = `${skill.name || 'skill'}.zip`;
      a.click();
    } catch (e) { toast(e.message); }
  });
  bindLifecycle((kind, _id, action) => action === 'delete' ? nav('skills') : renderSkill(id));
  detailTabs([{label: '发布新版本', indexes: [0]},
              {label: '版本与证据', indexes: [1]}]);
}


async function renderMcp() {
  setCrumb('MCP');
  const data = await get('/api/mcp/servers');
  const servers = data.items || [];
  view.innerHTML = pageHead('MCP', '所有 MCP 服务均通过注册接入；内置 MCP 也作为注册服务管理。工具在 MCP 模块内查看与绑定。', '') +
    (!data.enabled ? '<div class="notice warn">当前部署未启用外部 MCP（AGENTONE_MCP_EXTERNAL_ENABLED=false）。</div>' : '') +
    `<div class="card"><h2>注册 MCP 服务</h2><div class="formgrid">
       <div class="field"><label>名称</label><input class="input" id="mcp-name" placeholder="docs-mcp"></div>
       <div class="field"><label>接入类型</label><select class="select" id="mcp-transport"><option value="http">远程 Streamable HTTP</option><option value="sse" disabled>SSE（后续）</option><option value="self_hosted" disabled>自托管 MCP（后续）</option><option value="openapi" disabled>API 转 MCP（后续）</option></select></div>
       <div class="field"><label>URL</label><input class="input" id="mcp-url" placeholder="https://mcp.example.com/mcp"></div>
       <div class="field"><label>超时秒数</label><input class="input" id="mcp-timeout" type="number" min="3" max="60" value="15"></div>
       <div class="field"><label>&nbsp;</label><button class="btn primary" id="mcp-create" ${data.enabled ? '' : 'disabled'}>注册</button></div>
     </div><div class="field" style="margin-top:8px"><label>认证 Header（JSON，可选）</label><textarea class="textarea" id="mcp-headers" placeholder='{"Authorization":"Bearer ..."}' style="min-height:70px"></textarea><div class="small muted">Header 加密存储，不会回显。内网地址需加入 AGENTONE_MCP_EGRESS_ALLOW。</div></div></div>
     <div class="card"><h2>外部服务</h2>${servers.length ? `<table class="table"><thead><tr><th>名称</th><th>URL</th><th>工具</th><th>状态</th><th>最近错误</th><th></th></tr></thead><tbody>${servers.map(s => `<tr><td><button class="btn small ghost" data-mcp-open="${s.id}"><b>${esc(s.name)}</b></button></td><td class="mono">${esc(s.url)}</td><td><button class="btn small ghost" data-mcp-tools="${s.id}">${(s.tools||[]).length} 个工具</button></td><td>${statusBadge(s.state)}</td><td class="small muted">${esc((s.last_error||'').slice(0,80))}</td><td><div class="actions"><button class="btn small" data-mcp-tools="${s.id}">工具</button><button class="btn small" data-mcp-refresh="${s.id}" ${s.state==='ACTIVE'?'':'disabled'}>刷新</button>${componentActions('mcp',s)}</div></td></tr>`).join('')}</tbody></table>` : empty('还没有外部 MCP 服务。')}</div>`;
  bindComponentActions(async () => { await renderMcp(); attachTableTools(); enhanceResourceForms(); });
  $('#mcp-create').onclick = async () => {
    let headers = {};
    try { headers = JSON.parse($('#mcp-headers').value || '{}'); }
    catch (e) { return toast('认证 Header 不是合法 JSON'); }
    try {
      await post('/api/mcp/servers', {
        name: $('#mcp-name').value.trim(), url: $('#mcp-url').value.trim(),
        headers, timeout_seconds: Number($('#mcp-timeout').value || 15),
      });
      closeModal(); toast('已注册，正在刷新目录');
      nav('mcp');
    } catch (e) { toast(e.message); }
  };
  $$('[data-mcp-refresh]').forEach(b => b.onclick = async () => {
    try { const s = await post(`/api/mcp/servers/${b.dataset.mcpRefresh}/refresh`, {}); toast(`已刷新，${(s.tools||[]).length} 个工具`); nav('mcp'); }
    catch (e) { toast(e.message); }
  });
  $$('[data-mcp-state]').forEach(b => b.onclick = async () => {
    try { await post(`/api/mcp/servers/${b.dataset.mcpState}/state`, {action: b.dataset.action}); toast('已更新'); nav('mcp'); }
    catch (e) { toast(e.message); }
  });
  $$('[data-mcp-open]').forEach(b => b.onclick = () => nav('mcp', b.dataset.mcpOpen));
  $$('[data-mcp-tools]').forEach(b => b.onclick = async () => {
    try {
      const s = await get(`/api/mcp/servers/${b.dataset.mcpTools}`);
      modal('工具目录 · ' + s.name, (s.tools||[]).length ? `<table class="table"><thead><tr><th>工具</th><th>说明</th></tr></thead><tbody>${s.tools.map(t => `<tr><td class="mono">${esc(t.name)}</td><td>${esc(t.description||'-')}</td></tr>`).join('')}</tbody></table>` : '<div class="small muted">尚未刷新目录。</div>');
    } catch (e) { toast(e.message); }
  });
}


async function renderMcpServer(id) {
  setCrumb('MCP');
  const server = await get('/api/mcp/servers/' + id);
  const tools = server.tools || [];
  view.innerHTML = pageHead(server.name, 'MCP 服务详情与工具目录；工具绑定在 Agent 能力中按 MCP 槽位选择。',
    `<button class="btn" id="mcp-back">返回列表</button><button class="btn" id="mcp-refresh">刷新目录</button>`) +
    `<div class="stats"><div class="stat"><span>范围</span><b class="small" style="font-size:13px">${esc(server.scope === 'builtin' ? '平台内置' : '租户注册')}</b><small>${esc(server.transport)}</small></div><div class="stat"><span>状态</span><b class="small" style="font-size:13px">${esc(server.state)}</b><small>${server.has_auth ? '有认证 Header' : '无认证 Header'}</small></div><div class="stat"><span>工具</span><b>${tools.length}</b><small>目录快照</small></div><div class="stat"><span>地址</span><b class="small" style="font-size:12px;word-break:break-all">${esc(server.url)}</b><small>接入地址</small></div></div>
     <div class="card"><h2>工具目录</h2>${tools.length ? `<table class="table"><thead><tr><th>工具</th><th>说明</th><th>输入 Schema</th></tr></thead><tbody>${tools.map(t => `<tr><td class="mono">${esc(t.name)}</td><td>${esc(t.description || '-')}</td><td class="mono small">${esc(JSON.stringify(t.input_schema || t.inputSchema || {}))}</td></tr>`).join('')}</tbody></table>` : empty('目录为空，请刷新。')}</div>`;
  $('#mcp-back').onclick = () => nav('mcp');
  $('#mcp-refresh').onclick = async () => {
    try { await post(`/api/mcp/servers/${id}/refresh`, {}); toast('目录已刷新'); await renderMcpServer(id); }
    catch (e) { toast(e.message); }
  };
}

async function renderApiDocs() {
  setCrumb('API 文档');
  const spec = await get('/api/openapi.json');
  const rows = [];
  for (const [apiPath, operations] of Object.entries(spec.paths || {})) {
    for (const [method, op] of Object.entries(operations)) {
      rows.push({path: apiPath, method: method.toUpperCase(),
                 summary: op.summary || '',
                 tag: (op.tags || [])[0] || 'core'});
    }
  }
  view.innerHTML = pageHead('API 文档', '控制面接口速查；所有请求使用 Bearer 用户令牌。',
      '<a class="btn" href="/api/openapi.json" target="_blank" rel="noopener">OpenAPI JSON</a>') +
    `<div class="card"><h2>接口（${rows.length}）</h2><table class="table"><thead><tr><th>方法</th><th>路径</th><th>说明</th><th></th></tr></thead><tbody>${rows.map((r, i) => `<tr><td><span class="tag mono">${esc(r.method)}</span></td><td class="mono">${esc(r.path)}</td><td>${esc(r.summary)}</td><td><button class="btn small" data-copy="${i}">复制 curl</button></td></tr>`).join('')}</tbody></table></div>`;
  $$('[data-copy]').forEach(b => b.onclick = async () => {
    const row = rows[Number(b.dataset.copy)];
    const curl = `curl -s -X ${row.method} '${location.origin}${row.path}' \
  -H 'Authorization: Bearer $AGENTONE_TOKEN' -H 'Content-Type: application/json'`;
    try {
      await navigator.clipboard.writeText(curl);
      toast('已复制');
    } catch (e) { toast('复制失败，请手动选择'); }
  });
}

async function renderModels() {
  setCrumb('模型网关');
  const [models, originsResp] = await Promise.all([
    get('/api/model-connections'),
    get('/api/model-origins').catch(() => ({items: []}))
  ]);
  const origins = (originsResp.items || []).filter(o => o.state === 'ACTIVE');
  const originOptions = origins.map(o => `<option value="${esc(o.origin)}" data-id="${esc(o.id)}" data-builtin="${o.builtin ? '1' : '0'}">${esc(o.name)} · ${esc(o.origin)}</option>`).join('');
  view.innerHTML = pageHead('模型网关', '注册、测试和管理对话与 Embedding 连接；模型来源由平台统一批准，租户只需从已批准来源中选择。', '') +
    `<div class="card" style="grid-column:1/-1"><h2>模型连接</h2>
      ${origins.length ? '' : '<div class="notice warn" style="margin-bottom:12px">平台尚未配置可用模型来源，请联系平台管理员在「管理控制台 → 模型来源」中添加。</div>'}
      <div class="formgrid">
        <div class="field"><label for="mc-name">名称</label><input class="input" id="mc-name" placeholder="我的模型"></div>
        <div class="field"><label for="mc-kind">类型</label><select class="select" id="mc-kind"><option value="chat">对话</option><option value="embedding">Embedding</option></select></div>
        <div class="field hidden" id="mc-dimensions-field"><label for="mc-dimensions">向量维度</label><input id="mc-dimensions" class="input" type="number" min="1" max="8192" value="1024"></div>
        <div class="field"><label for="mc-provider">协议</label><select class="select" id="mc-provider"><option value="anthropic">Anthropic 兼容</option><option value="openai">OpenAI 兼容</option><option value="ollama" disabled>Ollama</option></select></div>
        <div class="field"><label for="mc-origin">模型来源</label><select class="select" id="mc-origin" ${origins.length ? '' : 'disabled'}><option value="">${origins.length ? '请选择已批准的模型来源' : '暂无已批准模型来源'}</option>${originOptions}</select><div class="hint">来源由平台管理员统一批准；如需接入新的模型域名，请联系平台管理员在「管理控制台 → 模型来源」添加。</div></div>
        <div class="field"><label for="mc-model">模型名</label><input class="input" id="mc-model" placeholder="例如：qwen2.5-7b"></div>
        <div class="field" id="mc-context-field"><label for="mc-context">上下文窗口 (Tokens)</label><input class="input" id="mc-context" type="number" min="512" max="10000000" placeholder="例如：qwen2.5-7b 为 8192；留空按模型连接元数据/默认"></div>
        <div class="field" id="mc-maxout-field"><label for="mc-maxout">最大输出 Token</label><input class="input" id="mc-maxout" type="number" min="1" max="1000000" placeholder="例如：2048；留空自动预留"></div>
        <div class="field"><label for="mc-key">API Key</label><input class="input" id="mc-key" type="password" autocomplete="off" placeholder="内网 vLLM 可留空；外部来源通常必填"></div>
        <div class="field"><label>&nbsp;</label><button class="btn primary" id="mc-create" ${origins.length ? '' : 'disabled'}>创建连接</button></div>
      </div>${(models.items||[]).length ? `<table class="table" style="margin-top:12px"><thead><tr><th>名称</th><th>协议/模型</th><th>来源</th><th>状态</th><th>操作</th></tr></thead><tbody>${(models.items||[]).map(m=>`<tr><td>${esc(m.name)}</td><td>${esc(m.provider)} / ${esc(m.model)}${m.model_kind === 'embedding' ? ' · Embedding (' + esc(m.embedding_dimensions) + ')' : ''}${m.context_window ? `<div class="tiny muted">上下文 ${esc(m.context_window)} · 最大输出 ${esc(m.max_output_tokens || '自动')}</div>` : ''}</td><td class="mono small">${esc(m.base_url)}</td><td>${statusBadge(m.state)}${m.last_test_error?`<div class="small muted">${esc(m.last_test_error)}</div>`:''}</td><td><div class="actions"><button class="btn small" data-mc-test="${esc(m.id)}">测试</button><button class="btn small" data-mc-config="${esc(m.id)}">上下文参数</button><button class="btn small" data-mc-key="${esc(m.id)}">更新 Key</button>${componentActions('models', m)}</div></td></tr>`).join('')}</tbody></table>` : '<div class="small muted" style="margin-top:10px">暂无模型连接。</div>'}</div>`;
  bindComponentActions(async () => { await renderModels(); attachTableTools(); enhanceResourceForms(); });
  const syncEmbeddingFields = () => {
    const embedding = $('#mc-kind').value === 'embedding';
    const provider = $('#mc-provider');
    provider.querySelector('[value="ollama"]').disabled = !embedding;
    provider.querySelector('[value="anthropic"]').disabled = embedding;
    if (provider.selectedOptions[0]?.disabled) provider.value = embedding ? 'ollama' : 'openai';
    $('#mc-dimensions-field').classList.toggle('hidden', !embedding);
    $('#mc-context-field').classList.toggle('hidden', embedding);
    $('#mc-maxout-field').classList.toggle('hidden', embedding);
  };
  $('#mc-kind').onchange = syncEmbeddingFields;
  $('#mc-origin').onchange = () => {
    const origin = $('#mc-origin').value || '';
    if (origin.includes('agentone-embedder')) {
      $('#mc-kind').value = 'embedding';
      syncEmbeddingFields();
    } else if (origin.includes('agentone-vllm')) {
      if ($('#mc-kind').value !== 'embedding') {
        $('#mc-kind').value = 'chat';
        syncEmbeddingFields();
        $('#mc-provider').value = 'openai';
      }
    }
  };
  $('#mc-create').onclick = async () => {
    const baseUrl = $('#mc-origin').value;
    if (!baseUrl) return toast('请选择已批准的模型来源');
    const button = $('#mc-create');
    button.disabled = true;
    try {
      await post('/api/model-connections', {
        name: $('#mc-name').value, provider: $('#mc-provider').value,
        base_url: baseUrl, model: $('#mc-model').value,
        api_key: $('#mc-key').value, model_kind: $('#mc-kind').value,
        embedding_dimensions: $('#mc-kind').value === 'embedding' ? Number($('#mc-dimensions').value) : null,
        context_window: $('#mc-kind').value === 'chat' && $('#mc-context').value ? Number($('#mc-context').value) : null,
        max_output_tokens: $('#mc-kind').value === 'chat' && $('#mc-maxout').value ? Number($('#mc-maxout').value) : null
      });
      $('#mc-key').value = '';
      closeModal();
      toast('模型连接已创建');
      await renderModels(); attachTableTools(); enhanceResourceForms();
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
  $$('[data-mc-config]').forEach(button => button.onclick = () => {
    const current = (models.items || []).find(m => m.id === button.dataset.mcConfig) || {};
    modal('模型上下文参数',
      `<p class="form-intro">设置该模型连接的上下文窗口与最大输出 Token；平台会按 window - prompt 预留输出空间并自动压缩上下文。</p>
       <div class="formgrid"><div class="field"><label for="mc-edit-context">上下文窗口 (Tokens)</label><input class="input" id="mc-edit-context" type="number" min="512" max="10000000" value="${current.context_window ?? ''}" placeholder="例如 8192"></div>
       <div class="field"><label for="mc-edit-maxout">最大输出 Token</label><input class="input" id="mc-edit-maxout" type="number" min="1" max="1000000" value="${current.max_output_tokens ?? ''}" placeholder="例如 2048"></div></div>
       <div class="small muted">留空表示不覆盖默认值；保存后立即对新请求生效。</div>`,
      '<button class="btn primary" id="mc-config-save">保存</button>');
    $('#mc-config-save').onclick = async () => {
      const val = id => $(id).value === '' ? null : Number($(id).value);
      const save = $('#mc-config-save'); save.disabled = true;
      try {
        await api(`/api/model-connections/${button.dataset.mcConfig}`, {
          method: 'PUT', body: JSON.stringify({context_window: val('#mc-edit-context'), max_output_tokens: val('#mc-edit-maxout')})
        });
        closeModal(); toast('模型上下文参数已更新');
        await renderModels(); attachTableTools(); enhanceResourceForms();
      } catch (e) { save.disabled = false; toast(e.message); }
    };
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
      await renderModels(); attachTableTools(); enhanceResourceForms();
    } catch (e) { toast(e.message); }
    finally { button.disabled = false; }
  });
}

async function renderMemory() {
  setCrumb('记忆');
  const [models, instances] = await Promise.all([get('/api/model-connections'), get('/api/memory-instances')]);
  view.innerHTML = pageHead('记忆', 'Memory 实例资源管理：创建、绑定服务、保留策略与生命周期；记忆数据管理进入实例详情。', '') +
    `<div class="card"><h2>Memory 实例</h2>
       <div class="small muted" style="margin-bottom:10px">实例是存储与计费边界；每个实例只能绑定一个服务。</div>
       <div class="formgrid"><div class="field"><label for="mi-name">名称</label><input class="input" id="mi-name"></div>
        <div class="field"><label for="mi-engine">引擎</label><select class="select" id="mi-engine"><option value="mem0">Mem0</option><option value="explicit">显式记忆</option></select></div>
        <div class="field"><label for="mi-model">抽取模型</label><select class="select" id="mi-model"><option value="">请选择</option>${(models.items || []).filter(m => m.state === 'ACTIVE' && m.model_kind !== 'embedding').map(m => `<option value="${esc(m.id)}">${esc(m.name)}</option>`).join('')}</select></div>
        <div class="field"><label for="mi-description">说明</label><input class="input" id="mi-description" placeholder="用途、数据边界"></div>
        <div class="field"><label for="mi-retention">保留天数</label><input class="input" id="mi-retention" type="number" min="0" max="3650" placeholder="留空=实例默认"></div>
        <div class="field"><label for="mi-default">默认实例</label><label class="checkline"><input type="checkbox" id="mi-default"> 新服务默认选中</label></div></div>
        <button class="btn primary" id="mi-create">创建实例</button>
        <table class="table" style="margin-top:14px"><thead><tr><th>实例</th><th>引擎</th><th>绑定服务</th><th>事实</th><th>状态</th><th>操作</th></tr></thead><tbody>${(instances.items || []).map(m => `<tr><td><b>${esc(m.name)}</b>${m.is_default ? ' <span class="tag">默认</span>' : ''}</td><td>${esc(m.engine)}</td><td>${esc(m.deployment_name || '未绑定')}</td><td>${m.active_facts || 0}</td><td>${statusBadge(m.state || 'ACTIVE')}</td><td><div class="actions"><button class="btn small" data-mi-open="${esc(m.id)}">详情</button>${!m.is_default && (m.state || 'ACTIVE') === 'ACTIVE' ? `<button class="btn small" data-mi-default="${esc(m.id)}">设为默认</button>` : ''}${m.engine === 'mem0' ? `<button class="btn small" data-mi-bind="${esc(m.id)}">换绑抽取模型</button>` : ''}${componentActions('memory-instances', {...m,state:m.state || 'ACTIVE'})}</div></td></tr>`).join('')}</tbody></table>
     </div>`;
  bindComponentActions(async () => { await renderMemory(); attachTableTools(); enhanceResourceForms(); });
  $('#mi-engine').onchange = () => { const explicit = $('#mi-engine').value === 'explicit'; $('#mi-model').disabled = explicit; $('#mi-model').required = !explicit; $('#mi-model').closest('.field').classList.toggle('hidden', explicit); };
  $('#mi-engine').onchange();
  $('#mi-create').onclick = async () => {
    const button = $('#mi-create');
    const engine = $('#mi-engine').value;
    button.disabled = true;
    try {
      await post('/api/memory-instances', {name: $('#mi-name').value, engine,
        model_connection_id: engine === 'mem0' ? $('#mi-model').value || null : null,
        description: $('#mi-description').value,
        retention_days: $('#mi-retention').value === '' ? null : Number($('#mi-retention').value),
        is_default: $('#mi-default').checked});
      closeModal(); toast('实例已创建');
      await renderMemory(); attachTableTools(); enhanceResourceForms();
    } catch (e) { toast(e.message); }
    finally { button.disabled = false; }
  };
  $$('[data-mi-open]').forEach(button => button.onclick = () => nav('memory', button.dataset.miOpen));
  $$('[data-mi-default]').forEach(button => button.onclick = async () => {
    try { await post(`/api/memory-instances/${button.dataset.miDefault}/default`, {is_default: true}); toast('已设为默认实例'); await renderMemory(); }
    catch (e) { toast(e.message); }
  });
  $$('[data-mi-bind]').forEach(button => button.onclick = () => {
    const instance = (instances.items || []).find(item => item.id === button.dataset.miBind);
    if (!instance) return;
    const choices = (models.items || []).filter(item => item.state === 'ACTIVE' && item.model_kind !== 'embedding');
    const options = choices.map(itemOverride =>
      `<option value="${esc(itemOverride.id)}" ${itemOverride.id === instance.model_connection_id ? 'selected' : ''}>${esc(itemOverride.name)}</option>`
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
        await renderMemory(); attachTableTools(); enhanceResourceForms();
      } catch (e) { toast(e.message); }
      finally { save.disabled = false; }
    };
  });
}

async function renderMemoryInstance(id) {
  setCrumb('记忆');
  const [m, models, factsResp, itemsResp, changesResp] = await Promise.all([
    get('/api/memory-instances/' + id), get('/api/model-connections'),
    get('/api/memory/facts?state=CANDIDATE&memory_instance_id=' + id + '&limit=20').catch(() => ({items: []})),
    get('/api/memory?memory_instance_id=' + id + '&limit=20').catch(() => ({items: []})),
    get('/api/memory/changes?state=PENDING&limit=20').catch(() => ({items: []}))
  ]);
  const model = (models.items || []).find(c => c.id === m.model_connection_id);
  const binding = (m.bindings || [])[0];
  const facts = factsResp.items || [];
  const items = itemsResp.items || [];
  const changes = (changesResp.items || []).filter(c => c.memory_instance_id === id);
  view.innerHTML = pageHead(m.name, '实例详情：数据管理、最终用户与绑定服务。',
    `<button class="btn" id="mi-back">返回列表</button><button class="btn" id="mi-make-default">设为默认</button>${componentActions('memory-instances', {...m,state:m.state || 'ACTIVE'})}`) +
    `<div class="stats">
      <div class="stat"><span>状态</span><b class="small" style="font-size:13px">${esc(m.state)}</b><small>${esc(m.engine)}</small></div>
      <div class="stat"><span>绑定服务</span><b class="small" style="font-size:13px">${esc(binding?.deployment_name || '未绑定')}</b><small>${binding ? esc(serviceModeLabel(binding.service_mode)) : ''}</small></div>
      <div class="stat"><span>活跃事实</span><b>${m.facts_active}</b><small>候选 ${m.facts_candidate}</small></div>
      <div class="stat"><span>最终用户</span><b>${m.end_users}</b><small>长期记忆 actor</small></div>
      <div class="stat"><span>显式条目</span><b>${m.items_active}</b><small>会话/长期键</small></div>
      <div class="stat"><span>保留</span><b class="small" style="font-size:13px">${m.retention_days == null ? '实例默认' : m.retention_days + ' 天'}</b><small>抽取模型 ${esc(model?.name || '-')}</small></div>
    </div>
    <div class="card"><h2>说明</h2><p>${esc(m.description || '未填写说明。')}</p></div>
    <div class="grid g2">
      <div class="card"><h2>抽取候选</h2><div class="small muted" style="margin-bottom:8px">候选事实默认不自动接受；接受后才参与检索。</div>${facts.length ? facts.map(f => `<div class="listrow"><div>${f.supersedes ? '更新提案 · ' : '新增提案 · '}${esc(f.preview || '')}${f.near_duplicate_of ? `<div class="small muted">与事实 ${esc(String(f.near_duplicate_of).slice(0,8))} 近似</div>` : ''}</div><div class="actions">${f.revision ? `<button class="btn small" data-fact-reveal="${esc(f.id)}">显示</button>` : ''}<button class="btn small primary" data-fact-accept="${esc(f.id)}">接受</button><button class="btn small danger" data-fact-reject="${esc(f.id)}">拒绝</button></div></div>`).join('') : empty('暂无候选。')}</div>
      <div class="card"><h2>显式记忆</h2>${items.length ? items.map(x => `<div class="listrow"><div><b>${esc(x.key)}</b><span>${esc(x.scope)} · r${x.revision}</span></div><div class="actions"><button class="btn small" data-item-reveal="${esc(x.id)}">显示</button><button class="btn small danger" data-item-delete="${esc(x.id)}" data-rev="${x.revision}">删除</button></div></div>`).join('') : empty('暂无显式记忆。')}</div>
    </div>
    <div class="card" style="margin-top:16px"><h2>删除提案</h2>${changes.length ? changes.map(c => `<div class="listrow"><div><b>${esc(c.action === 'delete' ? '删除事实' : c.action)}</b><span>${esc(c.current_text || c.fact_id)}</span></div><div class="actions"><button class="btn small danger" data-change-accept="${esc(c.id)}">接受删除</button><button class="btn small" data-change-reject="${esc(c.id)}">拒绝</button></div></div>`).join('') : empty('暂无删除提案。')}</div>
    <div class="card" style="margin-top:16px"><h2>最终用户</h2><div class="small muted" style="margin-bottom:8px">按最终用户查看长期记忆并执行数据删除；删除会清空该用户的记忆事实与条目，并写入审计。</div>${(m.end_user_list || []).length ? `<table class="table"><thead><tr><th>最终用户</th><th>活跃事实</th><th>最近写入</th><th></th></tr></thead><tbody>${m.end_user_list.map(u => `<tr><td class="mono">${esc(u.end_user_id)}</td><td>${u.facts}</td><td>${u.last_fact_at ? new Date(u.last_fact_at).toLocaleString() : '-'}</td><td><button class="btn small danger" data-mi-purge="${esc(u.end_user_id)}">删除该用户记忆</button></td></tr>`).join('')}</tbody></table>` : empty('还没有按最终用户写入记忆。')}</div>`;
  $('#mi-back').onclick = () => nav('memory');
  $('#mi-make-default').onclick = async () => {
    try { await post(`/api/memory-instances/${id}/default`, {is_default: true}); toast('已设为默认实例'); await renderMemoryInstance(id); }
    catch (e) { toast(e.message); }
  };
  $$('[data-mi-purge]').forEach(b => b.onclick = () => {
    const endUser = b.dataset.miPurge;
    modal('删除最终用户记忆', `<p>将删除最终用户 <b class="mono">${esc(endUser)}</b> 在实例 <b>${esc(m.name)}</b> 下的全部记忆事实与条目。</p><p class="small muted">删除后不可恢复；会写入审计。已有会话不会被关闭，但后续检索不再返回这些记忆。</p>`, `<button class="btn danger" id="mi-purge-confirm">确认删除</button>`);
    $('#mi-purge-confirm').onclick = async () => {
      const button = $('#mi-purge-confirm'); button.disabled = true;
      try {
        const result = await post(`/api/memory-instances/${id}/end-users/purge`, {end_user_id: endUser});
        closeModal(); toast(`已删除 ${result.facts} 条事实、${result.items} 条条目`);
        await renderMemoryInstance(id);
      } catch (e) { toast(e.message); button.disabled = false; }
    };
  });
  const decideMemoryChange = action => async event => {
    const button = event.currentTarget;
    const changeId = action === 'accept' ? button.dataset.changeAccept : button.dataset.changeReject;
    if (!changeId) return;
    button.disabled = true;
    try {
      await post(`/api/memory/changes/${changeId}/${action}`, {});
      toast(action === 'accept' ? '已接受删除提案' : '已拒绝删除提案');
      await renderMemoryInstance(id);
    } catch (e) { toast(e.message); button.disabled = false; }
  };
  $$('[data-change-accept]').forEach(b => b.onclick = decideMemoryChange('accept'));
  $$('[data-change-reject]').forEach(b => b.onclick = decideMemoryChange('reject'));
  bindComponentActions(async () => { await renderMemoryInstance(id); });
}

function usageKindLabel(kind) {
  return ({
    turn: '对话轮次', model_call: '模型调用', tool_call: '工具调用',
    model_input_tokens: '输入 Token', model_output_tokens: '输出 Token',
    input_tokens: '输入 Token', output_tokens: '输出 Token',
    session: '新建会话', file: '文件操作', workspace_bytes: 'Workspace 存储'
  }[kind] || kind);
}
function limitRowsHtml(items, field, editable, showPlatform) {
  if (!items || !items.length) return empty('暂无限制项。');
  return `<table class="table"><thead><tr><th>分组</th><th>限制项</th><th>当前上限</th>${showPlatform ? '<th>平台默认</th>' : ''}<th>范围</th>${editable ? '<th>设置</th>' : ''}</tr></thead><tbody>${items.map(i => `<tr><td><span class="tag">${esc(i.group || '其他')}</span></td><td><b>${esc(i.label || i.key)}</b><div class="tiny muted mono">${esc(i.key)}</div><div class="tiny muted">${esc(i.description || '')}</div></td><td>${esc(String(i.limit))}${i.unit ? ` <span class="small muted">${esc(i.unit)}</span>` : ''}${i.override ? ' <span class="tag">自定义</span>' : ''}</td>${showPlatform ? `<td>${esc(String(i.platform_limit ?? i.default))}</td>` : ''}<td class="small muted">${i.default} · ${i.min}-${i.max}</td>${editable ? `<td><input class="input" type="number" min="${i.min}" max="${i.max}" value="${i.limit}" data-${field}="${esc(i.key)}" style="max-width:130px"></td>` : ''}</tr>`).join('')}</tbody></table>`;
}
async function renderUsage() {
  setCrumb('用量与审计');
  const [u, modelUsage, quotas, notes, ops, serviceUsage, limitView] = await Promise.all([
    get('/api/usage'), get('/api/usage/models'), get('/api/quotas'),
    get('/api/notifications'), get('/api/ops/overview'),
    get('/api/usage/services'), get('/api/limits').catch(() => ({items: []})),
  ]);
  const totals = u.totals || {};
  const serviceRows = serviceUsage.items || [];
  const labels = {agents: '智能体数', versions_per_agent: '每智能体版本数',
    sessions_per_agent: '每智能体会话数', turns_per_session: '每会话轮次',
    files_per_session: '每会话文件数', session_bytes: '每会话文件字节',
    application_turns_per_minute: '应用每分钟轮次',
    mcp_turns_per_minute: 'MCP 每分钟轮次',
    a2a_turns_per_minute: 'A2A 每分钟轮次',
    agui_turns_per_minute: 'AG-UI 每分钟轮次',
    project_files: '项目共享文件数',
    project_bytes: '项目共享空间字节'};
  const usage = quotas.usage || {};
  const jobs = ops.jobs || {};
  const failed = ops.failed || [];
  const pool = (ops.pool || []).map(x => `${x.state}:${x.count}`).join(' · ') || '-';
  const pricing = serviceUsage.pricing || {};
  const priced = !!(pricing.input_per_1m || pricing.output_per_1m);
  const fmtCost = v => v == null ? '-' : `$${Number(v).toFixed(4)}`;
  const costNote = priced
    ? `（估算：输入 $${pricing.input_per_1m}/1M · 输出 $${pricing.output_per_1m}/1M）`
    : '（未配置单价，仅统计 Token）';
  const poolTargetRows = (ops.pool_targets || []).map(t =>
      `<dt>池目标 ${t.profile !== 'default' ? esc(t.profile.slice(0,12)) : ''}</dt><dd class="mono">desired=${t.desired} · ready=${t.ready} · pending=${t.pending} · weight=${t.weight}</dd>`).join('');
  view.innerHTML = pageHead('用量与审计', '查看当前账号的服务与模型用量、配额、运行观测和事件通知' + (priced ? '；按配置单价估算费用（非账单）。' : '；未配置单价，仅统计 Token，不生成账单。'), '') +
    `<div class="stats">${Object.entries(totals).map(([k,v])=>`<div class="stat"><span>${esc(usageKindLabel(k))}</span><b>${v}</b><small>累计用量</small></div>`).join('') || `<div class="stat"><span>暂无用量</span><b>0</b><small>还没有执行记录</small></div>`}</div>
     <div class="card"><h2>按服务用量 <span class="small muted">${costNote}</span></h2>${serviceRows.length ? `<table class="table"><thead><tr><th>服务</th><th>模式</th><th>轮次</th><th>模型调用</th><th>输入 Tokens</th><th>输出 Tokens</th>${priced ? '<th>估算成本</th>' : ''}</tr></thead><tbody>${serviceRows.map(s=>`<tr><td><b>${esc(s.name)}</b><div class="tiny muted mono">${esc(String(s.deployment_id||'').slice(0,8))}</div></td><td>${esc(s.service_mode)}</td><td>${s.turns}</td><td>${s.model_calls}</td><td>${s.input_tokens}</td><td>${s.output_tokens}</td>${priced ? `<td>${fmtCost(s.estimated_cost)}</td>` : ''}</tr>`).join('')}</tbody></table>` : empty('还没有服务用量记录。')}</div>
     <div class="grid g2">
       <div class="card"><h2>配额</h2><table class="table"><thead><tr><th>项目</th><th>当前上限</th><th>默认 / 范围</th><th>设置</th></tr></thead><tbody>${(quotas.items||[]).map(item => `<tr><td>${esc(labels[item.key] || item.key)}${usage[item.key] !== undefined ? ` <span class="small muted">已用 ${usage[item.key]}</span>` : ''}</td><td>${item.limit}${item.override ? ' <span class="tag">自定义</span>' : ''}</td><td class="small muted">${item.default} · ${item.min}-${item.max}</td><td><input class="input" type="number" min="${item.min}" max="${item.max}" value="${item.limit}" data-quota="${esc(item.key)}" style="max-width:120px"></td></tr>`).join('')}</tbody></table><div class="row" style="margin-top:10px"><button class="btn primary" id="quota-save">保存配额</button><span class="small muted">保存后立即生效；等于默认值时移除自定义。</span></div></div>
       <div class="card"><h2>运行观测</h2><dl class="kv"><dt>活动轮次</dt><dd>${ops.active_turns ?? 0}</dd><dt>队列</dt><dd class="mono">${esc(Object.entries(jobs).map(([k,v])=>`${k}:${v}`).join(' · ') || '-')}</dd><dt>释放待处理</dt><dd>${ops.release_pending ?? 0}</dd><dt>运行实例条目</dt><dd>${ops.runtime_entries ?? 0}</dd><dt>容器池</dt><dd class="mono">${esc(pool)}</dd>${(ops.pool_by_profile || []).length ? `<dt>池按 profile</dt><dd class="mono">${esc(ops.pool_by_profile.map(x => `${x.profile.slice(0,8)}:${x.state}=${x.count}`).join(' · '))}</dd>` : ''}${poolTargetRows ? `<dt>池目标(队列驱动·公平)</dt>` + '' : ''}${poolTargetRows}</dl>
         <h2 style="margin-top:18px">最近失败任务</h2>${failed.length ? `<table class="table"><thead><tr><th>类型</th><th>尝试</th><th>错误</th><th>时间</th></tr></thead><tbody>${failed.map(j => `<tr><td>${esc(j.kind)}<div class="tiny muted mono">${esc(String(j.id).slice(0,8))}</div></td><td>${j.attempts}</td><td class="small muted">${esc((j.error||'').slice(0,80))}</td><td>${new Date(j.updated_at).toLocaleString()}</td></tr>`).join('')}</tbody></table>` : '<div class="small muted">无失败任务。</div>'}</div>
     </div>
     <div class="card"><h2>当前生效限制 <span class="small muted">只读；租户管理员可在「租户与成员」修改</span></h2>${limitRowsHtml(limitView.items, 'limit', false, false)}</div>
     <div class="card"><h2>通知</h2><div class="formgrid">
        <div class="field"><label>Webhook URL</label><input class="input" id="note-url" placeholder="https://example.com/hooks/agentone"></div>
        <div class="field"><label>事件</label><div class="row"><label class="chip"><input type="checkbox" class="note-event" value="approval" checked> 审批</label><label class="chip"><input type="checkbox" class="note-event" value="turn_failed"> 轮次失败</label></div></div>
        <div class="field"><label>签名密钥（可选）</label><input class="input" id="note-secret" type="password" autocomplete="off"></div>
        <div class="field"><label>&nbsp;</label><button class="btn primary" id="note-create">添加通知</button></div>
      </div><div class="small muted" style="margin-top:8px">Webhook 由服务端调用，私网地址默认拒绝（与 MCP 出口 allowlist 共用）；签名头 X-AgentOne-Signature=sha256=HMAC(body)。</div>
      ${(notes.items||[]).length ? `<table class="table" style="margin-top:10px"><thead><tr><th>URL</th><th>事件</th><th>签名</th><th></th></tr></thead><tbody>${notes.items.map(n => `<tr><td class="mono">${esc(n.url)}</td><td>${(n.events||[]).join(', ')}</td><td>${n.has_secret ? '已配置' : '无'}</td><td><div class="actions"><button class="btn small" data-note-test="${n.id}">测试</button><button class="btn small danger" data-note-del="${n.id}">删除</button></div></td></tr>`).join('')}</tbody></table>` : '<div class="small muted" style="margin-top:10px">还没有通知渠道。</div>'}</div>
     <div class="card"><h2>模型用量 · 最近 ${modelUsage.window_days} 天 <span class="small muted">${costNote}</span></h2>${modelUsage.items.length ? `<table class="table"><thead><tr><th>连接</th><th>用途</th><th>成功</th><th>失败</th><th>输入 / 输出 Token</th><th>平均耗时</th>${priced ? '<th>估算成本</th>' : ''}</tr></thead><tbody>${modelUsage.items.map(item => `<tr><td>${esc(item.name || (item.connection_id ? '历史连接' : '平台默认模型'))}</td><td>${item.source === 'memory' ? 'Memory 抽取' : '服务推理'}</td><td>${item.succeeded}</td><td>${item.failed}</td><td>${item.input_tokens} / ${item.output_tokens}</td><td>${item.average_latency_ms} ms</td>${priced ? `<td>${fmtCost(item.estimated_cost)}</td>` : ''}</tr>`).join('')}</tbody></table>` : empty('近 7 天尚无模型用量。')}</div>
     <div class="card"><h2>最近计量事件</h2>${(u.recent||[]).length ? `<table class="table"><thead><tr><th>类型</th><th>数量</th><th>时间</th></tr></thead><tbody>${u.recent.map(x=>`<tr><td>${esc(usageKindLabel(x.kind))}</td><td>${x.quantity} ${esc(({count:'次',tokens:'Tokens',bytes:'Bytes'}[x.unit]||x.unit||'次'))}</td><td>${new Date(x.created_at).toLocaleString()}</td></tr>`).join('')}</tbody></table>` : empty('暂无用量。')}</div>`;
  $('#quota-save').onclick = async () => {
    const updates = {};
    $$('[data-quota]').forEach(input => { updates[input.dataset.quota] = Number(input.value); });
    try { await post('/api/quotas', {updates}); toast('配额已保存'); nav('usage'); }
    catch (e) { toast(e.message); }
  };
  $('#note-create').onclick = async () => {
    const events = $$('.note-event').filter(x => x.checked).map(x => x.value);
    try {
      await post('/api/notifications', {url: $('#note-url').value.trim(), events, secret: $('#note-secret').value});
      toast('已添加通知'); nav('usage');
    } catch (e) { toast(e.message); }
  };
  $$('[data-note-test]').forEach(b => b.onclick = async () => {
    try { await post(`/api/notifications/${b.dataset.noteTest}/test`, {}); toast('测试通知已发送'); }
    catch (e) { toast(e.message); }
  });
  $$('[data-note-del]').forEach(b => b.onclick = async () => {
    try { await post(`/api/notifications/${b.dataset.noteDel}/delete`, {}); toast('已删除'); nav('usage'); }
    catch (e) { toast(e.message); }
  });
}

async function renderTenant(param) {
  setCrumb('租户与成员');
  const me = ME || await get('/api/me');
  ME = me;
  const platformAdmin = Boolean(me.platform_admin || me.role === 'admin');
  const tenantAdmin = Boolean(me.tenant_admin)
    || (me.tenants || []).some(t => t.role === 'admin');
  if (!platformAdmin && !tenantAdmin) {
    view.innerHTML = pageHead('租户与成员', '仅平台管理员或租户管理员可用。', '') +
      '<div class="notice warn">当前账号没有租户管理权限；资源范围仍由账户所属租户决定。</div>';
    return;
  }
  const allTenants = platformAdmin
    ? ((await get('/api/admin/tenants')).items || [])
    : (me.tenants || []).filter(t => t.role === 'admin');
  let selected = param || '';
  if (!selected || !allTenants.some(t => t.id === selected)) {
    selected = (allTenants.find(t => t.id === me.tenant_id) || allTenants[0] || {}).id
      || me.tenant_id;
  }
  let members = {items: []}, quota = {}, tenantLimits = {items: [], error: null};
  if (selected) {
    [members, quota, tenantLimits] = await Promise.all([
      get('/api/tenants/' + selected + '/members').catch(e => ({error: e.message})),
      get('/api/tenants/' + selected + '/quota').catch(e => ({error: e.message})),
      get('/api/tenants/' + selected + '/limits').catch(e => ({items: [], error: e.message}))
    ]);
  }
  const t = allTenants.find(x => x.id === selected)
    || {id: selected, name: selected, state: 'ACTIVE'};
  const rows = members.items || [];
  const tenantCards = allTenants.length
    ? `<div class="tenant-grid" role="list">${allTenants.map(x => `<button type="button" role="listitem" class="tenant-card${x.id === selected ? ' active' : ''}" data-tenant-open="${esc(x.id)}">
        <div class="tenant-card-top"><b>${esc(x.name)}</b>${statusBadge(x.state || 'ACTIVE')}</div>
        <div class="small muted mono">${esc(x.id)}</div>
        <div class="tenant-card-foot">${platformAdmin ? `${x.member_count ?? 0} 名成员` : '当前管理的租户'}${x.id === selected ? ' · 正在查看' : ''}</div>
      </button>`).join('')}</div>`
    : `<div class="card">${empty('还没有租户。')}</div>`;
  const roleLabel = role => role === 'admin' ? '<span class="badge ok">租户管理员</span>' : '<span class="badge gray">成员</span>';
  view.innerHTML = pageHead('租户与成员', '租户是资源隔离与配额边界；在租户内创建登录用户并分配角色，用户使用用户名和密码登录控制台。',
    (platformAdmin ? '<button class="btn primary" id="tenant-create">创建租户</button>' : '')) +
    tenantCards +
    `<div class="tenant-detail-head">
      <div><h2>${esc(t.name)}</h2><div class="small muted">租户 ID <span class="mono">${esc(t.id)}</span> · 成员、角色与配额仅作用于本租户</div></div>
      <div class="actions"><button class="btn primary" id="tenant-user-create">新建用户</button><button class="btn" id="tenant-existing-add">添加已有账号</button></div>
    </div>
    <div class="grid g2">
      <div class="card"><div class="row between"><h2>成员与权限</h2><span class="badge gray">${rows.length} 人</span></div>
        <div class="small muted" style="margin-bottom:10px">成员可创建自己的智能体、Runtime 与应用；租户管理员可管理本租户成员、配额和策略。至少保留一名租户管理员。</div>
        ${members.error ? `<div class="notice warn">${esc(members.error)}</div>` : rows.length ? `<table class="table"><thead><tr><th>用户</th><th>角色</th><th>加入时间</th><th>操作</th></tr></thead><tbody>${rows.map(m => `<tr><td><b>${esc(m.username)}</b>${m.user_id === me.id ? ' <span class="tag">我</span>' : ''}<div class="tiny muted mono">${esc(String(m.user_id).slice(0, 8))}</div></td><td>${roleLabel(m.role || 'user')}</td><td>${new Date(m.created_at).toLocaleString()}</td><td><div class="actions">${m.role === 'admin' ? `<button class="btn small" data-member-role="${esc(m.user_id)}" data-role="user">设为成员</button>` : `<button class="btn small" data-member-role="${esc(m.user_id)}" data-role="admin">设为管理员</button>`}<button class="btn small" data-member-password="${esc(m.user_id)}" data-username="${esc(m.username)}">重置密码</button><button class="btn small danger" data-member-remove="${esc(m.user_id)}" data-username="${esc(m.username)}">移除</button></div></td></tr>`).join('')}</tbody></table>` : empty('暂无成员。点击“新建用户”创建租户账号。')}
      </div>
      <div class="card"><h2>资源配额</h2><div class="small muted" style="margin-bottom:10px">控制该租户可创建的版本数、活动会话数与累计用量上限；留空表示不设该项上限。</div>
        ${quota.error ? `<div class="notice warn">${esc(quota.error)}</div>` : `<table class="table no-tools"><thead><tr><th>配额项</th><th>上限</th></tr></thead><tbody>${[['version_limit','版本上限'],['session_limit','活动会话上限'],['usage_limit','累计用量上限'],['inflight_limit','在途并发上限']].map(([k,label]) => `<tr><td>${label}</td><td><input class="input" type="number" min="0" style="max-width:150px" data-tenant-quota="${k}" value="${quota[k] == null ? '' : quota[k]}" placeholder="不限制"></td></tr>`).join('')}</tbody></table><div class="form-actions"><button class="btn primary" id="tenant-quota-save">保存配额</button><span class="small muted">保存后新请求立即按新上限校验。</span></div>`}
      </div>
    </div>
    <div class="card" style="margin-top:16px"><h2>运行限制 <span class="small muted">租户覆盖平台默认值；留空恢复平台值</span></h2>
      <div class="small muted" style="margin-bottom:10px">这些限制控制输入/模型、文件/工具、知识库、Memory、MCP、技能与策略规模；保存后新请求立即生效。</div>
      ${tenantLimits.error ? `<div class="notice warn">${esc(tenantLimits.error)}</div>` : limitRowsHtml(tenantLimits.items, 'tenant-limit', true, true)}
      ${tenantLimits.error ? '' : `<div class="row" style="margin-top:10px"><button class="btn primary" id="tenant-limits-save">保存运行限制</button><span class="small muted">输入平台值表示清除租户覆盖。</span></div>`}
    </div>`;
  if ($('#tenant-create')) $('#tenant-create').onclick = () => {
    modal('创建租户', `<p class="form-intro">创建独立的租户空间，并为其生成第一名租户管理员账号；该管理员可直接使用用户名和密码登录控制台。</p>
      <div class="field"><label for="tc-name">租户名称</label><input class="input" id="tc-name" placeholder="例如：华东销售事业部"></div>
      <div class="field"><label for="tc-admin">管理员用户名</label><input class="input" id="tc-admin" autocomplete="off" placeholder="例如：sales-admin"></div>
      <div class="formgrid"><div class="field"><label for="tc-password">初始密码</label><input class="input" id="tc-password" type="password" autocomplete="new-password" placeholder="至少 8 位"></div><div class="field"><label for="tc-password2">确认密码</label><input class="input" id="tc-password2" type="password" autocomplete="new-password" placeholder="再次输入初始密码"></div></div>
      <div class="small muted">创建后可继续在租户内新建成员、分配角色并配置资源配额。</div>`,
      '<button class="btn primary" id="tc-submit">创建租户</button>');
    $('#tc-submit').onclick = async () => {
      const name = $('#tc-name').value.trim();
      const username = $('#tc-admin').value.trim();
      const password = $('#tc-password').value;
      const confirm = $('#tc-password2').value;
      if (!name) return toast('请输入租户名称');
      if (!username) return toast('请输入管理员用户名');
      if (password.length < 8) return toast('初始密码至少 8 位');
      if (password !== confirm) return toast('两次输入的密码不一致');
      const button = $('#tc-submit'); button.disabled = true;
      try {
        const r = await post('/api/admin/tenants', {name, admin_username: username, admin_password: password});
        closeModal();
        toast(`租户已创建，管理员 ${username} 可登录`);
        nav('tenant', r.id);
      } catch (e) { button.disabled = false; }
    };
  };
  $$('[data-tenant-open]').forEach(b => b.onclick = () => nav('tenant', b.dataset.tenantOpen));
  if ($('#tenant-user-create')) $('#tenant-user-create').onclick = () => {
    modal(`新建用户 · ${t.name}`, `<p class="form-intro">在 <b>${esc(t.name)}</b> 下创建一个可直接登录控制台的账号。</p>
      <div class="field"><label for="tu-name">用户名</label><input class="input" id="tu-name" autocomplete="off" placeholder="例如：builder-a"></div>
      <div class="formgrid"><div class="field"><label for="tu-password">初始密码</label><input class="input" id="tu-password" type="password" autocomplete="new-password" placeholder="至少 8 位"></div><div class="field"><label for="tu-password2">确认密码</label><input class="input" id="tu-password2" type="password" autocomplete="new-password" placeholder="再次输入初始密码"></div></div>
      <div class="field"><label for="tu-role">角色</label><select class="select" id="tu-role"><option value="user">成员 · 创建并使用自己的资源</option><option value="admin">租户管理员 · 管理成员、配额与策略</option></select></div>
      <div class="small muted">成员只能访问自己创建的资源；租户管理员可管理本租户成员、配额与策略。</div>`,
      '<button class="btn primary" id="tu-submit">创建用户</button>');
    $('#tu-submit').onclick = async () => {
      const username = $('#tu-name').value.trim();
      const password = $('#tu-password').value;
      const confirm = $('#tu-password2').value;
      const role = $('#tu-role').value;
      if (!username) return toast('请输入用户名');
      if (password.length < 8) return toast('初始密码至少 8 位');
      if (password !== confirm) return toast('两次输入的密码不一致');
      const button = $('#tu-submit'); button.disabled = true;
      try {
        await post(`/api/tenants/${selected}/users`, {username, password, role});
        closeModal();
        toast(`用户 ${username} 已创建`);
        nav('tenant', selected);
      } catch (e) { button.disabled = false; }
    };
  };
  if ($('#tenant-existing-add')) $('#tenant-existing-add').onclick = () => {
    modal(`添加已有账号 · ${t.name}`, `<p class="form-intro">如果账号已在平台其他租户中存在，可按用户名加入本租户并分配角色。</p>
      <div class="field"><label for="tenant-member-name">用户名</label><input class="input" id="tenant-member-name" placeholder="输入已有账号的用户名"></div>
      <div class="field"><label for="tenant-member-role">租户角色</label><select class="select" id="tenant-member-role"><option value="user">成员</option><option value="admin">租户管理员</option></select></div>`,
      '<button class="btn primary" id="tenant-member-add">添加成员</button>');
    $('#tenant-member-add').onclick = async () => {
      const username = $('#tenant-member-name').value.trim();
      if (!username) return toast('请输入用户名');
      const button = $('#tenant-member-add'); button.disabled = true;
      try {
        await post(`/api/tenants/${selected}/members`, {username, role: $('#tenant-member-role').value});
        closeModal(); toast('已添加到租户'); nav('tenant', selected);
      } catch (e) { button.disabled = false; }
    };
  };
  $$('[data-member-role]').forEach(b => b.onclick = async () => {
    try {
      await api(`/api/tenants/${selected}/members/${b.dataset.memberRole}/role`,
        {method: 'PUT', body: JSON.stringify({role: b.dataset.role})});
      toast('角色已更新'); nav('tenant', selected);
    } catch (e) { toast(e.message); }
  });
  $$('[data-member-password]').forEach(b => b.onclick = () => {
    modal(`重置密码 · ${b.dataset.username}`, `<p class="form-intro">为账号 <b>${esc(b.dataset.username)}</b> 设置新的登录密码；重置后该账号现有登录会话将失效。</p>
      <div class="formgrid"><div class="field"><label for="mp-password">新密码</label><input class="input" id="mp-password" type="password" autocomplete="new-password" placeholder="至少 8 位"></div><div class="field"><label for="mp-password2">确认新密码</label><input class="input" id="mp-password2" type="password" autocomplete="new-password" placeholder="再次输入新密码"></div></div>`,
      '<button class="btn primary" id="mp-submit">重置密码</button>');
    $('#mp-submit').onclick = async () => {
      const password = $('#mp-password').value;
      if (password.length < 8) return toast('新密码至少 8 位');
      if (password !== $('#mp-password2').value) return toast('两次输入的密码不一致');
      const button = $('#mp-submit'); button.disabled = true;
      try {
        await post(`/api/tenants/${selected}/members/${b.dataset.memberPassword}/password`, {password});
        closeModal(); toast('密码已重置，现有会话已失效');
      } catch (e) { button.disabled = false; }
    };
  });
  $$('[data-member-remove]').forEach(b => b.onclick = async () => {
    const username = b.dataset.username || '该成员';
    if (!confirm(`将 ${username} 从本租户移除？其账号仍保留，可再次加入。`)) return;
    try {
      await del(`/api/tenants/${selected}/members/${b.dataset.memberRemove}`);
      toast('已移除成员'); nav('tenant', selected);
    } catch (e) { toast(e.message); }
  });
  if ($('#tenant-quota-save')) $('#tenant-quota-save').onclick = async () => {
    const body = {};
    $$('[data-tenant-quota]').forEach(input => {
      body[input.dataset.tenantQuota] = input.value === '' ? null : Number(input.value);
    });
    try { await post(`/api/tenants/${selected}/quota`, body); toast('租户配额已保存'); nav('tenant', selected); }
    catch (e) { toast(e.message); }
  };
  if ($('#tenant-limits-save')) $('#tenant-limits-save').onclick = async () => {
    const updates = {};
    $$('[data-tenant-limit]').forEach(input => { updates[input.dataset.tenantLimit] = input.value === '' ? null : Number(input.value); });
    try { await post(`/api/tenants/${selected}/limits`, {updates}); toast('租户运行限制已保存'); nav('tenant', selected); }
    catch (e) { toast(e.message); }
  };
}

let policyLayer = 'loop';
const POLICY_ACTIONS = {
  loop: ['loop.execute'],
  tool: ['tool.invoke', 'rag.query', 'tool.fs.write'],
  app: ['endpoint.session.create', 'endpoint.call', 'endpoint.result.read',
        'endpoint.stream.open', 'endpoint.file.write', 'endpoint.session.token',
        'endpoint.protocol.discover']
};
const POLICY_TOOL_KINDS = [
  {id: 'code', name: 'Code 执行'}, {id: 'browser', name: 'Browser 浏览器'},
  {id: 'rag', name: '知识检索'}, {id: 'mcp', name: 'MCP 工具'}, {id: 'tool_fs', name: '文件写入'}
];
const POLICY_PROTOCOLS = [
  {id: 'http', name: 'HTTP'}, {id: 'mcp', name: 'MCP'},
  {id: 'a2a', name: 'A2A'}, {id: 'agui', name: 'AG-UI'}
];
const POLICY_LAYERS = {
  loop: {name: '运行准入', short: 'Loop', desc: '控制智能体的启动运行：允许、需人工审批或拒绝。',
         hint: '每次会话提交轮次前按本域规则判定；可按智能体、Runtime 或外部应用限定范围。'},
  tool: {name: '工具与能力调用', short: 'Tool', desc: '控制工具调用、知识检索与文件写入；可按智能体、Runtime、外部应用或工具类型限定范围。',
         hint: '工具执行前判定；本域支持人工审批，未被规则命中时沿用模型/工具版本既有审批设置。'},
  app: {name: '外部应用接入', short: 'App', desc: '控制客户应用访问 Runtime Endpoint 的动作与协议；仅支持允许或拒绝。',
         hint: '外部请求进入 Endpoint 前判定；可按外部应用、Runtime、协议与动作限定范围。'}
};
function policyActionLabel(action) {
  return ({
    'loop.execute': '启动运行',
    'tool.invoke': '工具调用', 'rag.query': '知识检索', 'tool.fs.write': '文件写入',
    'endpoint.session.create': '创建会话', 'endpoint.call': '提交调用',
    'endpoint.result.read': '读取结果', 'endpoint.stream.open': '订阅事件',
    'endpoint.file.write': '写文件', 'endpoint.session.token': '申请会话令牌',
    'endpoint.protocol.discover': '协议发现', 'endpoint.read': '读取访问'
  }[action] || action);
}
function policyToolLabel(kind) {
  const found = POLICY_TOOL_KINDS.find(k => k.id === kind);
  return found ? found.name : kind;
}
function policyProtocolLabel(p) {
  const found = POLICY_PROTOCOLS.find(k => k.id === p);
  return found ? found.name : protocolLabel(p);
}
function policyEffectMeta(effect) {
  return ({
    deny: {label: '拒绝', cls: 'danger', text: '拒绝'},
    require_approval: {label: '需人工审批', cls: 'warn', text: '需审批'},
    allow: {label: '允许', cls: 'ok', text: '允许'}
  }[effect] || {label: effect || '-', cls: 'gray', text: effect || '-'});
}
function policyShort(id) { return String(id || '').slice(0, 8); }
function policyName(map, id) { return map.get(id) || policyShort(id); }
function buildPolicyMaps(agents, deployments, apps, members, mcpServers) {
  const agentName = new Map(), runtimeName = new Map(), appName = new Map();
  const memberName = new Map(), mcpName = new Map();
  const agentsList = (agents || []).map(a => { agentName.set(a.id, a.name); return {id: a.id, name: a.name}; });
  const deploymentsList = (deployments || []).map(d => { runtimeName.set(d.id, d.name); return {id: d.id, name: d.name}; });
  const appsList = (apps || []).map(a => { appName.set(a.id, a.name); return {id: a.id, name: a.name}; });
  const membersList = (members || []).map(m => { const name = m.username || m.name || m.user_id; memberName.set(m.user_id || m.id, name); return {id: m.user_id || m.id, name}; });
  const mcpList = (mcpServers || []).filter(s => s.state !== 'OFFLINE').map(s => {
    const tools = (s.tools || []).map(t => typeof t === 'string' ? t : (t && t.name)).filter(Boolean);
    mcpName.set(s.id, s.name);
    return {id: s.id, name: s.name, tools};
  });
  return {agentsList, deploymentsList, appsList, membersList, mcpList, agentName, runtimeName, appName, memberName, mcpName};
}
const POLICY_TARGET_META = {
  workspace: {label: '工作空间（用户）', list: 'membersList', map: 'memberName'},
  agent: {label: '智能体（Agent Harness）', list: 'agentsList', map: 'agentName'},
  runtime: {label: '智能体运行时（Runtime）', list: 'deploymentsList', map: 'runtimeName'},
  mcp: {label: '外部 MCP 服务', list: 'mcpList', map: 'mcpName'},
  application: {label: '外部客户应用', list: 'appsList', map: 'appName'}
};
function policyTargetName(kind, id, maps) {
  const meta = POLICY_TARGET_META[kind];
  return meta ? policyName(maps[meta.map], id) : policyShort(id);
}
function policyBindingTargetLabel(binding, maps) {
  const meta = POLICY_TARGET_META[binding.target_kind];
  const name = policyTargetName(binding.target_kind, binding.target_id, maps);
  const detail = binding.target_detail ? ` · 工具 ${binding.target_detail}` : '';
  if (binding.target_kind === 'workspace') return `工作空间：${name}${detail}`;
  return `${meta ? meta.label : binding.target_kind}：${name}${detail}`;
}
function policyDecisionSource(d, maps) {
  if (d.policy_set_id) {
    const setName = d.policy_set_name || d.policy_set_id;
    const detail = d.binding_target_detail ? ` · 工具 ${d.binding_target_detail}` : '';
    const target = d.binding_target_kind
      ? ` · ${policyTargetName(d.binding_target_kind, d.binding_target_id, maps)}${detail}`
      : '';
    return `资源策略 · ${setName} r${d.policy_set_version ?? '-'}${target}`;
  }
  const baseline = `租户基线 r${d.policy_version ?? '-'}`;
  return baseline + (d.platform_policy_version != null ? ' · 平台 r' + d.platform_policy_version : '');
}
function policyFormFromRule(layer, rule) {
  const base = {effect: 'deny', reason: '', actions: [], tools: [], agents: [], runtimes: [], apps: [], protocols: [], id: null};
  if (!rule || typeof rule !== 'object' || Array.isArray(rule)) return {...base, advanced: true, raw: rule};
  const raw = JSON.parse(JSON.stringify(rule));
  const form = {...base, effect: rule.effect || 'deny', reason: rule.reason || '', id: rule.id || null};
  const adv = () => ({...base, advanced: true, raw});
  if (!['deny', 'require_approval', 'allow'].includes(form.effect)) return adv();
  if (layer === 'app' && form.effect === 'require_approval') return adv();
  for (const key of Object.keys(rule)) {
    if (!['effect', 'reason', 'actions', 'tools', 'when', 'id'].includes(key)) return adv();
  }
  if (rule.actions !== undefined) {
    if (!Array.isArray(rule.actions)) return adv();
    const actions = rule.actions.map(String);
    if (actions.some(a => !POLICY_ACTIONS[layer].includes(a))) return adv();
    if (layer === 'loop' && (actions.length !== 1 || actions[0] !== 'loop.execute')) return adv();
    if (layer !== 'loop') form.actions = actions;
  }
  if (rule.tools !== undefined) {
    if (layer !== 'tool' || !Array.isArray(rule.tools)) return adv();
    const tools = rule.tools.map(String);
    if (tools.some(t => !POLICY_TOOL_KINDS.some(k => k.id === t))) return adv();
    form.tools = tools;
  }
  if (rule.when !== undefined) {
    if (!rule.when || typeof rule.when !== 'object' || Array.isArray(rule.when)) return adv();
    const parseCond = cond => {
      if (Array.isArray(cond)) return cond.map(String);
      if (cond && typeof cond === 'object' && Object.keys(cond).length === 1) {
        if (Object.prototype.hasOwnProperty.call(cond, 'eq')) {
          if (cond.eq === null || typeof cond.eq === 'object') return null;
          return [String(cond.eq)];
        }
        if (Array.isArray(cond.in)) return cond.in.map(String);
      }
      return null;
    };
    const fieldMap = {'subject.agent_id': 'agents', 'resource.deployment_id': 'runtimes',
                      'subject.application_id': 'apps', 'resource.protocol': 'protocols'};
    for (const [path, cond] of Object.entries(rule.when)) {
      const key = fieldMap[path];
      if (!key) return adv();
      if (key === 'protocols' && layer !== 'app') return adv();
      const values = parseCond(cond);
      if (!values) return adv();
      if (key === 'protocols' && values.some(v => !POLICY_PROTOCOLS.some(p => p.id === v))) return adv();
      form[key] = values;
    }
  }
  return form;
}
function policyRuleFromForm(layer, form) {
  const rule = {effect: form.effect, reason: String(form.reason || '').trim()};
  if (form.id) rule.id = form.id;
  if (layer === 'loop') rule.actions = ['loop.execute'];
  else if (form.actions && form.actions.length) rule.actions = [...form.actions];
  if (layer === 'tool' && form.tools && form.tools.length) rule.tools = [...form.tools];
  const when = {};
  if (form.agents && form.agents.length) when['subject.agent_id'] = {in: [...form.agents]};
  if (form.runtimes && form.runtimes.length) when['resource.deployment_id'] = {in: [...form.runtimes]};
  if (form.apps && form.apps.length) when['subject.application_id'] = {in: [...form.apps]};
  if (layer === 'app' && form.protocols && form.protocols.length) when['resource.protocol'] = {in: [...form.protocols]};
  if (Object.keys(when).length) rule.when = when;
  return rule;
}
function describePolicyRule(layer, rule, maps) {
  const actions = Array.isArray(rule.actions) ? rule.actions : [];
  const title = actions.length
    ? actions.map(policyActionLabel).join(' · ')
    : (layer === 'loop' ? '启动运行' : (layer === 'tool' ? '全部工具动作' : '全部外部应用动作'));
  const tags = [];
  if (Array.isArray(rule.tools) && rule.tools.length) tags.push('工具：' + rule.tools.map(policyToolLabel).join('、'));
  const when = rule.when || {};
  const valuesOf = cond => {
    if (Array.isArray(cond)) return cond.map(String);
    if (cond && typeof cond === 'object') {
      if (Array.isArray(cond.in)) return cond.in.map(String);
      if (Object.prototype.hasOwnProperty.call(cond, 'eq')) return [String(cond.eq)];
    }
    return null;
  };
  for (const [path, cond] of Object.entries(when)) {
    const values = valuesOf(cond);
    const label = values ? values.join('、') : JSON.stringify(cond);
    if (path === 'subject.agent_id') tags.push('智能体：' + (values ? values.map(id => policyName(maps.agentName, id)).join('、') : label));
    else if (path === 'resource.deployment_id') tags.push('Runtime：' + (values ? values.map(id => policyName(maps.runtimeName, id)).join('、') : label));
    else if (path === 'subject.application_id') tags.push('外部应用：' + (values ? values.map(id => policyName(maps.appName, id)).join('、') : label));
    else if (path === 'resource.protocol') tags.push('协议：' + (values ? values.map(policyProtocolLabel).join('、') : label));
    else tags.push(path + '：' + label);
  }
  if (Array.isArray(rule.roles) && rule.roles.length) tags.push('角色：' + rule.roles.join('、'));
  if (!tags.length) tags.push('租户内全部对象');
  return {title, tags, reason: rule.reason || '未填写说明，命中时使用默认原因'};
}
function policyDecisionResource(d) {
  const r = d.resource || {};
  const kindLabels = {loop: '智能体运行', code: 'Code 工具', browser: 'Browser 工具', rag: '知识检索',
                      mcp: 'MCP 工具', tool_fs: '文件写入', endpoint: '外部入口'};
  const parts = [];
  if (r.kind) parts.push(kindLabels[r.kind] || r.kind);
  if (r.deployment_id) parts.push('Runtime ' + policyShort(r.deployment_id));
  if (r.protocol) parts.push(policyProtocolLabel(r.protocol));
  if (r.mode) parts.push(({managed: '托管', runtime: 'Runtime', builtin: '内置', external: '外部', direct: '直接'}[r.mode] || r.mode));
  if (r.server) parts.push('服务 ' + r.server);
  if (r.tool) parts.push('工具 ' + r.tool);
  if (r.path) parts.push(r.path);
  return parts.join(' · ') || '-';
}
function policyChips(group, items, selected) {
  if (!items.length) return '<span class="small muted">暂无可选资源</span>';
  return items.map(item => `<label class="chip"><input type="checkbox" data-group="${group}" value="${esc(item.id)}" ${selected.includes(item.id) ? 'checked' : ''}> ${esc(item.name)}</label>`).join('');
}
function policyEditorRuleHtml(layer, form, index, maps) {
  if (form.advanced) {
    return `<div class="rule-editor" data-index="${index}">
      <div class="rule-editor-head"><b>规则 ${index + 1} · 高级规则</b><div class="actions"><button type="button" class="btn small danger rule-remove" data-remove="${index}">删除规则</button></div></div>
      <div class="notice warn">该规则包含高级匹配条件（如上下文参数、角色或复合条件），请使用 JSON 编辑；保存时会按该 JSON 生效。</div>
      <textarea class="input rule-advanced-json" data-field="advanced" rows="5" spellcheck="false" style="font-family:monospace">${esc(JSON.stringify(form.raw, null, 2))}</textarea>
    </div>`;
  }
  const effects = layer === 'app'
    ? [['deny','拒绝'],['allow','允许']]
    : [['deny','拒绝'],['require_approval','需人工审批'],['allow','允许']];
  const actionSection = layer === 'tool'
    ? `<div class="field"><label>适用动作 <span class="small muted">不勾选表示全部工具动作</span></label><div class="scope-row">${POLICY_ACTIONS.tool.map(a => `<label class="chip"><input type="checkbox" data-group="actions" value="${a}" ${form.actions.includes(a) ? 'checked' : ''}> ${esc(policyActionLabel(a))}</label>`).join('')}</div></div>`
    : layer === 'app'
      ? `<div class="field"><label>适用动作 <span class="small muted">不勾选表示全部应用动作</span></label><div class="scope-row">${POLICY_ACTIONS.app.map(a => `<label class="chip"><input type="checkbox" data-group="actions" value="${a}" ${form.actions.includes(a) ? 'checked' : ''}> ${esc(policyActionLabel(a))}</label>`).join('')}</div></div>`
      : `<div class="field"><label>适用动作</label><div class="scope-row"><span class="tag gray">启动运行（loop.execute）</span></div></div>`;
  const toolSection = layer === 'tool'
    ? `<div class="field"><label>工具类型 <span class="small muted">不勾选表示全部工具类型</span></label><div class="scope-row">${POLICY_TOOL_KINDS.map(k => `<label class="chip"><input type="checkbox" data-group="tools" value="${k.id}" ${form.tools.includes(k.id) ? 'checked' : ''}> ${esc(k.name)}</label>`).join('')}</div></div>`
    : '';
  const protocolSection = layer === 'app'
    ? `<div class="field"><label>接入协议 <span class="small muted">不勾选表示全部协议</span></label><div class="scope-row">${POLICY_PROTOCOLS.map(p => `<label class="chip"><input type="checkbox" data-group="protocols" value="${p.id}" ${form.protocols.includes(p.id) ? 'checked' : ''}> ${esc(p.name)}</label>`).join('')}</div></div>`
    : '';
  return `<div class="rule-editor" data-index="${index}">
    <div class="rule-editor-head"><b>规则 ${index + 1}</b><div class="actions"><select class="select rule-effect" data-field="effect" aria-label="处理方式">${effects.map(([v, label]) => `<option value="${v}" ${form.effect === v ? 'selected' : ''}>${label}</option>`).join('')}</select><button type="button" class="btn small danger rule-remove" data-remove="${index}">删除规则</button></div></div>
    <div class="field"><label>触发原因</label><input class="input rule-reason" data-field="reason" value="${esc(form.reason || '')}" placeholder="例如：生产环境启动需管理员审批"></div>
    ${actionSection}${toolSection}${protocolSection}
    <div class="scope-panel">
      <div class="scope-panel-title">适用范围 <span class="small muted">不勾选表示租户内全部对象</span></div>
      <div class="scope-groups">
        <div class="scope-group"><div class="scope-label">智能体</div><div class="scope-row">${policyChips('agents', maps.agentsList, form.agents)}</div></div>
        <div class="scope-group"><div class="scope-label">Runtime</div><div class="scope-row">${policyChips('runtimes', maps.deploymentsList, form.runtimes)}</div></div>
        <div class="scope-group"><div class="scope-label">外部应用</div><div class="scope-row">${policyChips('apps', maps.appsList, form.apps)}</div></div>
      </div>
    </div>
  </div>`;
}
function openPolicyEditor(layer, active, maps, options = {}) {
  const meta = POLICY_LAYERS[layer];
  const isSet = Boolean(options.set || options.createSet);
  const set = options.set || null;
  let forms = ((set ? set.active?.rules?.rules : active?.rules?.rules) || []).map(rule => policyFormFromRule(layer, rule));
  if (!forms.length) forms = [policyFormFromRule(layer, {effect: 'deny', reason: ''})];
  const title = isSet
    ? (set ? `编辑策略集 · ${set.name}` : `新建策略集 · ${meta.name}`)
    : `编辑租户基线 · ${meta.name}`;
  const intro = isSet
    ? `策略集归属当前租户并独立版本化，可绑定到工作空间、智能体、Runtime、MCP 服务或外部应用。保存后会创建新版本并立即对绑定对象生效。`
    : `租户基线护栏适用于当前租户的所有资源，只能收紧，不会被资源策略放宽。${meta.hint} 保存后会创建新版本并立即生效。`;
  const setFields = isSet
    ? `<div class="formgrid"><div class="field"><label for="policy-set-name">策略集名称</label><input class="input" id="policy-set-name" value="${esc(set ? set.name : '')}" placeholder="例如：生产 Runtime 审批策略" ${set ? 'readonly' : ''}></div><div class="field"><label for="policy-set-description">策略集说明</label><input class="input" id="policy-set-description" value="${esc(set ? set.description : '')}" placeholder="用途与适用对象" ${set ? 'readonly' : ''}></div></div>`
    : '';
  modal(title, `<p class="form-intro">${esc(intro)}</p>
    ${setFields}
    <div class="field"><label for="policy-note">版本说明</label><input class="input" id="policy-note" placeholder="例如：生产 Runtime 启动需管理员审批"></div>
    <div class="policy-editor" id="policy-editor">
      <div class="row between"><b>规则列表</b><button type="button" class="btn small" id="rule-add">＋ 添加规则</button></div>
      <div id="policy-editor-rules"></div>
    </div>`,
    '<button class="btn primary" id="policy-save">保存并生效</button>');
  const container = $('#policy-editor-rules');
  const renderForms = () => {
    container.innerHTML = forms.map((form, i) => policyEditorRuleHtml(layer, form, i, maps)).join('');
    $$('.rule-remove', container).forEach(btn => btn.onclick = () => {
      const i = Number(btn.dataset.remove);
      syncForms();
      forms.splice(i, 1);
      renderForms();
    });
  };
  const syncForms = () => {
    $$('.rule-editor', container).forEach(card => {
      const i = Number(card.dataset.index);
      const form = forms[i];
      if (!form) return;
      if (form.advanced) {
        const ta = card.querySelector('.rule-advanced-json');
        if (ta) { try { form.raw = JSON.parse(ta.value); } catch (e) { form.raw = ta.value; } }
        return;
      }
      const effect = card.querySelector('[data-field="effect"]');
      const reason = card.querySelector('[data-field="reason"]');
      if (effect) form.effect = effect.value;
      if (reason) form.reason = reason.value;
      for (const group of ['actions', 'tools', 'agents', 'runtimes', 'apps', 'protocols']) {
        if (!(group in form)) continue;
        form[group] = $$(`input[data-group="${group}"]`, card).filter(x => x.checked).map(x => x.value);
      }
    });
  };
  renderForms();
  $('#rule-add').onclick = () => {
    syncForms();
    forms.push(policyFormFromRule(layer, {effect: 'deny', reason: ''}));
    renderForms();
    container.lastElementChild?.scrollIntoView({block: 'nearest'});
  };
  $('#policy-save').onclick = async () => {
    syncForms();
    const rules = [];
    for (const form of forms) {
      if (form.advanced) {
        try {
          const parsed = typeof form.raw === 'string' ? JSON.parse(form.raw) : form.raw;
          if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('规则必须为对象');
          rules.push(parsed);
        } catch (e) { return toast('高级规则 JSON 无效：' + e.message); }
      } else {
        rules.push(policyRuleFromForm(layer, form));
      }
    }
    const note = $('#policy-note').value.trim();
    const button = $('#policy-save'); button.disabled = true;
    try {
      if (isSet) {
        if (set) {
          await post(`/api/policy/sets/${set.id}/versions`, {rules, note});
          toast('策略集已更新并生效');
        } else {
          const name = $('#policy-set-name').value.trim();
          const description = $('#policy-set-description').value.trim();
          if (!name) { button.disabled = false; return toast('请输入策略集名称'); }
          await post('/api/policy/sets', {layer, name, description, rules, note});
          toast('策略集已创建并生效');
        }
      } else {
        await post('/api/policy/versions', {layer, rules, note});
        toast('基线策略已保存并生效');
      }
      closeModal();
      policyLayer = layer;
      await renderPolicy();
    } catch (e) { button.disabled = false; }
  };
}
function openPolicySetMetaModal(layer, set) {
  modal(`编辑策略集信息 · ${set.name}`, `<p class="form-intro">修改策略集名称与说明，不影响规则版本与已绑定对象；策略集继续沿用当前生效版本。</p>
    <div class="field"><label for="policy-set-meta-name">策略集名称</label><input class="input" id="policy-set-meta-name" value="${esc(set.name)}"></div>
    <div class="field"><label for="policy-set-meta-description">策略集说明</label><input class="input" id="policy-set-meta-description" value="${esc(set.description || '')}" placeholder="用途与适用对象"></div>`,
    '<button class="btn primary" id="policy-set-meta-save">保存信息</button>');
  $('#policy-set-meta-save').onclick = async () => {
    const name = $('#policy-set-meta-name').value.trim();
    if (!name) return toast('请输入策略集名称');
    const button = $('#policy-set-meta-save'); button.disabled = true;
    try {
      await post(`/api/policy/sets/${set.id}/update`, {name, description: $('#policy-set-meta-description').value.trim()});
      closeModal(); toast('策略集信息已更新'); policyLayer = layer; await renderPolicy();
    } catch (e) { button.disabled = false; }
  };
}
function policyExplainKinds(layer) {
  if (layer === 'loop') return ['workspace', 'agent', 'runtime', 'application'];
  if (layer === 'tool') return ['workspace', 'agent', 'runtime', 'mcp', 'application'];
  return ['workspace', 'runtime', 'application'];
}
function policyExplainCardHtml(layer, maps) {
  const kinds = policyExplainKinds(layer);
  const actions = layer === 'loop'
    ? [['loop.execute', '启动运行']]
    : layer === 'tool'
      ? POLICY_ACTIONS.tool.map(a => [a, policyActionLabel(a)])
      : POLICY_ACTIONS.app.map(a => [a, policyActionLabel(a)]);
  const preferred = layer === 'app'
    ? (maps.appsList.length ? 'application' : 'workspace')
    : (maps.deploymentsList.length ? 'runtime' : kinds[0]);
  return `<div class="card policy-explain-card">
    <div class="row between"><h2>生效策略查询</h2><span class="badge gray">只读预览 · 不记录决策</span></div>
    <div class="small muted" style="margin-bottom:12px">选择对象与动作，预览平台规则、租户基线和所有命中的资源策略如何合并，以及最终结果与每条规则是否命中。</div>
    <div class="formgrid">
      <div class="field"><label for="policy-explain-kind-${layer}">对象类型</label><select class="select" id="policy-explain-kind-${layer}">${kinds.map(k => `<option value="${k}" ${k === preferred ? 'selected' : ''}>${esc(POLICY_TARGET_META[k].label)}</option>`).join('')}</select></div>
      <div class="field"><label for="policy-explain-target-${layer}">具体对象</label><select class="select" id="policy-explain-target-${layer}"></select></div>
      <div class="field ${layer === 'tool' ? '' : 'hidden'}" id="policy-explain-tool-field-${layer}"><label for="policy-explain-tool-${layer}">工具类型</label><select class="select" id="policy-explain-tool-${layer}">${POLICY_TOOL_KINDS.map(k => `<option value="${k.id}">${esc(k.name)}</option>`).join('')}</select></div>
      <div class="field ${layer === 'app' ? '' : 'hidden'}" id="policy-explain-protocol-field-${layer}"><label for="policy-explain-protocol-${layer}">接入协议</label><select class="select" id="policy-explain-protocol-${layer}">${POLICY_PROTOCOLS.map(k => `<option value="${k.id}">${esc(k.name)}</option>`).join('')}</select></div>
      <div class="field"><label for="policy-explain-action-${layer}">动作</label><select class="select" id="policy-explain-action-${layer}">${actions.map(([v, label]) => `<option value="${v}">${esc(label)}</option>`).join('')}</select></div>
    </div>
    <div class="form-actions"><button type="button" class="btn primary" data-policy-explain-run="${layer}">查询生效策略</button></div>
    <div id="policy-explain-result-${layer}" class="policy-explain-result"></div>
  </div>`;
}
function initPolicyExplain(layer, maps) {
  const kindEl = document.getElementById(`policy-explain-kind-${layer}`);
  const targetEl = document.getElementById(`policy-explain-target-${layer}`);
  const runBtn = document.querySelector(`[data-policy-explain-run="${layer}"]`);
  if (!kindEl || !targetEl || !runBtn) return;
  const renderTargets = () => {
    const kind = kindEl.value;
    const list = maps[POLICY_TARGET_META[kind].list] || [];
    targetEl.innerHTML = list.length
      ? list.map(item => `<option value="${esc(item.id)}">${esc(item.name)}</option>`).join('')
      : '<option value="">暂无可选对象</option>';
  };
  kindEl.onchange = renderTargets;
  renderTargets();
  runBtn.onclick = async () => {
    const kind = kindEl.value;
    const targetId = targetEl.value;
    if (!targetId) return toast('请选择具体对象');
    const action = document.getElementById(`policy-explain-action-${layer}`).value;
    const subject = {roles: kind === 'application' ? ['application'] : ['workload']};
    const resource = {};
    if (kind === 'workspace') subject.owner_id = targetId;
    if (kind === 'agent') subject.agent_id = targetId;
    if (kind === 'runtime') { subject.deployment_id = targetId; resource.deployment_id = targetId; }
    if (kind === 'mcp') { resource.kind = 'mcp'; resource.server_id = targetId; resource.mode = 'external'; }
    if (kind === 'application') subject.application_id = targetId;
    if (layer === 'loop') {
      resource.kind = 'loop';
    } else if (layer === 'tool') {
      resource.kind = kind === 'mcp' ? 'mcp' : document.getElementById(`policy-explain-tool-${layer}`).value;
    } else {
      resource.kind = 'endpoint';
      resource.protocol = document.getElementById(`policy-explain-protocol-${layer}`).value;
      subject.roles = ['application'];
    }
    const out = document.getElementById(`policy-explain-result-${layer}`);
    runBtn.disabled = true;
    out.innerHTML = '<div class="small muted">正在计算生效策略…</div>';
    try {
      const result = await post('/api/policy/explain', {layer, action, resource, subject, context: {}});
      const eff = policyEffectMeta(String(result.decision || '').toLowerCase());
      const trace = (result.trace || []).map(t => {
        let label;
        if (t.source === 'platform') label = `平台策略${t.revision != null ? ' r' + t.revision : '（未配置）'}`;
        else if (t.source === 'tenant') label = `租户基线${t.revision != null ? ' r' + t.revision : '（未配置）'}`;
        else label = `资源策略 · ${t.policy_set_name || t.policy_set_id} r${t.revision} → ${POLICY_TARGET_META[t.target_kind]?.label || t.target_kind}：${policyTargetName(t.target_kind, t.target_id, maps)}${t.target_detail ? ' · 工具 ' + t.target_detail : ''}`;
        const m = t.match;
        return `<li><span class="badge ${m ? 'ok' : 'gray'}">${m ? '命中' : '未命中'}</span><span>${esc(label)}</span>${m ? `<span class="small muted">→ ${esc(policyEffectMeta(String(m.decision).toLowerCase()).label)}：${esc(m.reason || m.effect)}</span>` : ''}</li>`;
      }).join('');
      const sourceText = result.decision === 'ALLOW' && result.source === 'default'
        ? '默认允许（未命中规则）'
        : policyDecisionSource(result, maps);
      out.innerHTML = `<div class="explain-head"><span class="badge ${eff.cls}" data-decision="${esc(result.decision)}">${esc(eff.label)}</span><b>最终结果</b><span class="small muted">${esc(sourceText)}</span></div>
        <div class="explain-reason"><span class="small muted">原因</span> ${esc(result.reason || '-')}</div>
        <ul class="explain-trace">${trace || '<li class="small muted">没有可评估的策略来源</li>'}</ul>`;
    } catch (e) {
      out.innerHTML = `<div class="notice warn" role="alert">查询失败：${esc(e.message)}</div>`;
    } finally { runBtn.disabled = false; }
  };
}
function openPolicySetVersions(layer, set) {
  const versions = set.versions || [];
  modal(`策略集版本 · ${set.name}`, `<p class="form-intro">策略集独立版本化；这里只影响绑定到该策略集的对象，不影响租户基线或其他策略集。</p>
    <table class="table no-tools"><thead><tr><th>版本</th><th>状态</th><th>说明</th><th>创建时间</th><th></th></tr></thead><tbody>${versions.map(v => `<tr><td>r${v.revision}</td><td>${v.state === 'ACTIVE' ? '<span class="badge ok">当前生效</span>' : '<span class="badge gray">历史版本</span>'}</td><td class="small muted">${esc(v.note || '-')}</td><td class="small">${new Date(v.created_at).toLocaleString()}</td><td>${v.state === 'ACTIVE' ? '' : `<button type="button" class="btn small" data-policy-set-activate="${esc(set.id)}" data-layer="${esc(layer)}" data-revision="${v.revision}">回切</button>`}</td></tr>`).join('')}</tbody></table>`, '');
  $$('#modal-root [data-policy-set-activate]').forEach(btn => btn.onclick = async () => {
    btn.disabled = true;
    try {
      await post(`/api/policy/sets/${btn.dataset.policySetActivate}/activate`, {revision: Number(btn.dataset.revision)});
      closeModal(); toast('策略集已回切版本'); policyLayer = layer; await renderPolicy();
    } catch (e) { btn.disabled = false; }
  });
}
function openPolicyBindModal(layer, maps, sets) {
  const meta = POLICY_LAYERS[layer];
  if (!sets.length) { toast('请先新建一个策略集'); return; }
  const kinds = ['workspace', 'agent', 'runtime', 'mcp', 'application'];
  modal(`绑定资源策略 · ${meta.name}`, `<p class="form-intro">把策略集绑定到资源后，只对命中的对象生效；与租户基线、其他绑定叠加时取最严结果。同一对象同一策略域只保留一个绑定，重新绑定会替换旧绑定。</p>
    <div class="formgrid">
      <div class="field"><label for="bind-target-kind">适用对象类型</label><select class="select" id="bind-target-kind">${kinds.map(k => `<option value="${k}">${esc(POLICY_TARGET_META[k].label)}</option>`).join('')}</select><div class="hint">工作空间（用户）按资源所有者生效，可作为该用户资源的默认策略。</div></div>
      <div class="field"><label for="bind-target-id">具体对象</label><select class="select" id="bind-target-id"></select></div>
      <div class="field hidden" id="bind-mcp-tool-field"><label for="bind-target-detail">MCP 工具（可选）</label><select class="select" id="bind-target-detail"><option value="">全部工具（服务级绑定）</option></select><div class="hint">选择具体工具后只对该工具生效；服务级与工具级绑定可并存，按最严规则合并。</div></div>
      <div class="field"><label for="bind-policy-set">策略集</label><select class="select" id="bind-policy-set">${sets.map(s => `<option value="${esc(s.id)}">${esc(s.name)}（r${s.active?.revision ?? '?'}）</option>`).join('')}</select></div>
      <div class="field"><label for="bind-pinned">版本方式</label><select class="select" id="bind-pinned"></select></div>
    </div>`,
    '<button class="btn primary" id="policy-bind-submit">绑定策略</button>');
  const setMap = new Map(sets.map(s => [s.id, s]));
  const renderMcpTools = () => {
    const kind = $('#bind-target-kind').value;
    const field = $('#bind-mcp-tool-field');
    if (field) field.classList.toggle('hidden', kind !== 'mcp');
    if (kind !== 'mcp') { $('#bind-target-detail').innerHTML = '<option value="">全部工具（服务级绑定）</option>'; return; }
    const item = (maps.mcpList || []).find(x => x.id === $('#bind-target-id').value);
    const tools = item?.tools || [];
    $('#bind-target-detail').innerHTML = '<option value="">全部工具（服务级绑定）</option>' +
      tools.map(tool => `<option value="${esc(tool)}">${esc(tool)}</option>`).join('');
  };
  const renderTargets = () => {
    const kind = $('#bind-target-kind').value;
    const list = maps[POLICY_TARGET_META[kind].list] || [];
    $('#bind-target-id').innerHTML = list.length
      ? list.map(item => `<option value="${esc(item.id)}">${esc(item.name)}</option>`).join('')
      : '<option value="">暂无可选对象</option>';
    renderMcpTools();
  };
  const renderPins = () => {
    const set = setMap.get($('#bind-policy-set').value);
    const versions = set?.versions || [];
    $('#bind-pinned').innerHTML = `<option value="">跟随最新版本</option>` + versions.map(v => `<option value="${v.revision}">固定 r${v.revision}${v.state === 'ACTIVE' ? '（当前）' : ''}</option>`).join('');
  };
  $('#bind-target-kind').onchange = renderTargets;
  $('#bind-target-id').onchange = renderMcpTools;
  $('#bind-policy-set').onchange = renderPins;
  renderTargets(); renderPins();
  $('#policy-bind-submit').onclick = async () => {
    const targetKind = $('#bind-target-kind').value;
    const targetId = $('#bind-target-id').value;
    const policySetId = $('#bind-policy-set').value;
    if (!targetId) return toast('请选择具体对象');
    if (!policySetId) return toast('请选择策略集');
    const pinned = $('#bind-pinned').value;
    const button = $('#policy-bind-submit'); button.disabled = true;
    try {
      const targetDetail = targetKind === 'mcp' ? ($('#bind-target-detail').value || null) : null;
      await post('/api/policy/bindings', {layer, policy_set_id: policySetId, target_kind: targetKind, target_id: targetId, target_detail: targetDetail, pinned_revision: pinned ? Number(pinned) : null});
      closeModal(); toast('资源策略已绑定'); policyLayer = layer; await renderPolicy();
    } catch (e) { button.disabled = false; }
  };
}

function policyRuleCardHtml(layer, rule, maps) {
  const desc = describePolicyRule(layer, rule, maps);
  const eff = policyEffectMeta(rule.effect);
  return `<div class="rule-card">
    <div class="rule-card-top"><span class="badge ${eff.cls}">${esc(eff.label)}</span><b>${esc(desc.title)}</b></div>
    <div class="rule-scope-line"><span class="small muted">适用范围</span>${desc.tags.map(t => `<span class="tag gray">${esc(t)}</span>`).join('')}</div>
    <div class="rule-reason"><span class="small muted">触发原因</span> ${esc(desc.reason)}</div>
    <details class="policy-raw"><summary>查看规则明细</summary><pre class="codebox">${esc(JSON.stringify(rule, null, 2))}</pre></details>
  </div>`;
}
function policyPanelHtml(layer, data, maps, selfMode = false) {
  const meta = POLICY_LAYERS[layer];
  const layerData = data.layers?.[layer] || {};
  const active = layerData.active;
  const versions = layerData.versions || [];
  const sets = layerData.sets || [];
  const bindings = layerData.bindings || [];
  const rules = (active && active.rules && active.rules.rules) || [];
  const decisions = (data.decisions || []).filter(d => d.layer === layer).slice(0, 20);
  const hidden = layer === policyLayer ? '' : ' hidden';
  const ruleCards = rules.length ? rules.map(rule => policyRuleCardHtml(layer, rule, maps)).join('')
    : `<div class="policy-empty"><b>尚未配置租户基线规则</b><span>默认允许所有请求。租户基线是强制护栏，适用于全部资源；${selfMode ? '基线由租户管理员维护，你可以在下方为自己拥有的资源创建策略集并绑定。' : '也可新建策略集绑定到具体工作空间、智能体、Runtime、MCP 服务或外部应用。'}</span>${selfMode ? '' : `<button type="button" class="btn" data-policy-edit="${layer}">配置租户基线</button>`}</div>`;
  const bindingRows = bindings.map(b => `<tr>
    <td><b>${esc(policyBindingTargetLabel(b, maps))}</b><div class="tiny muted mono">${esc(b.target_kind)} · ${esc(policyShort(b.target_id))}</div></td>
    <td><b>${esc(b.policy_set_name)}</b></td>
    <td>${b.pinned_revision != null ? `固定 r${b.pinned_revision}` : `跟随最新 r${b.active_revision ?? '-'}`}</td>
    <td class="small muted">${new Date(b.created_at).toLocaleString()}</td>
    <td><div class="actions">${b.editable === false ? '<span class="badge gray">租户管理员管理</span>' : `<button type="button" class="btn small danger" data-policy-unbind="${esc(b.id)}" data-layer="${layer}">解除绑定</button>`}</div></td>
  </tr>`).join('');
  const setRows = sets.map(set => {
    const activeVersion = set.active || {};
    const ruleCount = activeVersion.rules?.rules?.length || 0;
    return `<tr>
      <td><b>${esc(set.name)}</b><div class="tiny muted">${esc(set.description || '暂无说明')}${set.created_by ? ' · 创建人 ' + esc(set.created_by) : ''}</div></td>
      <td><span class="badge ok">生效 r${activeVersion.revision ?? '-'}</span>${(set.versions || []).length > 1 ? `<div class="tiny muted">共 ${set.versions.length} 个版本</div>` : ''}</td>
      <td>${ruleCount} 条规则</td>
      <td>${set.binding_count ?? 0} 个绑定</td>
      <td><div class="actions">
        <button type="button" class="btn small" data-policy-set-meta="${esc(set.id)}" data-layer="${layer}">编辑信息</button>
        <button type="button" class="btn small" data-policy-set-edit="${esc(set.id)}" data-layer="${layer}">编辑规则</button>
        <button type="button" class="btn small" data-policy-set-versions="${esc(set.id)}" data-layer="${layer}">版本记录</button>
        <button type="button" class="btn small danger" data-policy-set-delete="${esc(set.id)}" data-layer="${layer}" ${(set.binding_count || 0) > 0 ? 'disabled title="请先解除绑定"' : ''}>删除</button>
      </div></td>
    </tr>`;
  }).join('');
  return `<section class="policy-panel" id="policy-panel-${layer}" role="tabpanel"${hidden}>
    <div class="card">
      <div class="row between policy-panel-head">
        <div><h2>租户基线护栏 · ${esc(meta.name)} <span class="small muted">${esc(meta.short)}</span></h2><div class="small muted">${esc(meta.desc)} 基线适用于全部资源，只能收紧，不会被资源策略放宽。</div></div>
        <div class="actions">${active ? `<span class="badge ok">生效 r${active.revision}</span>${selfMode ? '' : `<button type="button" class="btn primary" data-policy-edit="${layer}">编辑基线</button>`}` : ''}</div>
      </div>
      ${ruleCards}
    </div>
    <div class="card">
      <div class="row between policy-panel-head">
        <div><h2>资源策略</h2><div class="small muted">策略集独立版本化，可绑定到工作空间（用户）、智能体、Runtime、MCP 服务或外部应用；仅命中的对象生效，与基线叠加取最严。</div></div>
        <div class="actions"><button type="button" class="btn" data-policy-set-new="${layer}">新建策略集</button><button type="button" class="btn primary" data-policy-bind-new="${layer}">绑定策略</button></div>
      </div>
      <div class="small muted" style="margin:12px 0 8px">已绑定资源（${bindings.length}）</div>
      ${bindings.length ? `<table class="table"><thead><tr><th>适用对象</th><th>策略集</th><th>生效版本</th><th>绑定时间</th><th>操作</th></tr></thead><tbody>${bindingRows}</tbody></table>` : '<div class="empty compact">尚未绑定资源策略；资源当前只使用平台与租户基线。</div>'}
      <div class="small muted" style="margin:16px 0 8px">策略集（${sets.length}）</div>
      ${sets.length ? `<table class="table"><thead><tr><th>策略集</th><th>当前版本</th><th>规则</th><th>使用方</th><th>操作</th></tr></thead><tbody>${setRows}</tbody></table>` : '<div class="empty compact">暂无策略集。新建策略集后，可绑定到具体工作空间或资源，独立维护版本与规则。</div>'}
    </div>
    ${policyExplainCardHtml(layer, maps)}
    <div class="card">
      <div class="row between"><h2>规则说明</h2><span class="badge gray">${esc(meta.short)}</span></div>
      <div class="policy-facts">
        <div><b>按域评估</b><span>${esc(meta.hint)}</span></div>
        <div><b>基线 + 资源策略</b><span>平台规则、租户基线规则和所有命中的资源策略同时评估；资源策略可叠加更严规则，但不能放宽基线。</span></div>
        <div><b>匹配与优先级</b><span>动作、工具类型、适用范围和高级条件需同时满足；同域取最严：拒绝 &gt; 需人工审批 &gt; 允许；同级别平台优先，未命中默认允许。</span></div>
      </div>
    </div>
    <div class="grid g2">
      <div class="card"><div class="row between"><h2>最近决策</h2><span class="badge gray">${decisions.length} 条</span></div>
        ${decisions.length ? `<table class="table"><thead><tr><th>时间</th><th>动作</th><th>对象</th><th>结果</th><th>原因</th><th>策略来源</th></tr></thead><tbody>${decisions.map(d => { const eff = policyEffectMeta(String(d.decision || '').toLowerCase()); return `<tr><td class="small">${new Date(d.created_at).toLocaleString()}</td><td>${esc(policyActionLabel(d.action))}</td><td class="small muted">${esc(policyDecisionResource(d))}</td><td><span class="badge ${eff.cls}" data-decision="${esc(d.decision)}">${esc(eff.label)}</span></td><td class="small muted">${esc(d.reason || '-')}</td><td class="small">${esc(policyDecisionSource(d, maps))}</td></tr>`; }).join('')}</tbody></table>` : '<div class="empty compact">暂无决策记录。触发运行、工具调用或外部访问后会在此展示判定结果。</div>'}
      </div>
      <div class="card"><div class="row between"><h2>基线版本记录</h2><span class="badge gray">${selfMode ? '只读' : versions.length + ' 个版本'}</span></div>
        ${selfMode ? '<div class="empty compact">租户基线与版本记录由租户管理员维护；成员可在“资源策略”中管理自己的策略集与绑定。</div>' : versions.length ? `<table class="table"><thead><tr><th>版本</th><th>状态</th><th>说明</th><th>创建时间</th><th></th></tr></thead><tbody>${versions.slice(0, 8).map(v => `<tr><td>r${v.revision}</td><td>${v.state === 'ACTIVE' ? '<span class="badge ok">当前生效</span>' : '<span class="badge gray">历史版本</span>'}</td><td class="small muted">${esc(v.note || '-')}</td><td class="small">${new Date(v.created_at).toLocaleString()}</td><td>${v.state === 'ACTIVE' ? '' : `<button type="button" class="btn small" data-policy-activate="${layer}" data-revision="${v.revision}">回切</button>`}</td></tr>`).join('')}</tbody></table>` : '<div class="empty compact">保存租户基线后会生成版本记录，可随时回切。</div>'}
      </div>
    </div>
  </section>`;
}
async function renderPolicy() {
  setCrumb('策略与审批');
  const me = ME || await get('/api/me');
  ME = me;
  const platformAdmin = Boolean(me.platform_admin || me.role === 'admin');
  const tenantAdmin = Boolean(me.tenant_admin) || (me.tenants || []).some(t => t.role === 'admin');
  const tenantId = me.tenant_id || me.tenant?.id || '';
  const [data, catalog, agentsResp, deploymentsResp, appsResp, mcpResp] = await Promise.all([
    get('/api/policy?layer=all'),
    get('/api/policy/catalog').catch(() => null),
    get('/api/agents').catch(() => ({items: []})),
    get('/api/deployments').catch(() => ({items: []})),
    get('/api/applications').catch(() => ({items: []})),
    get('/api/mcp/servers').catch(() => ({items: []}))
  ]);
  const layers = data.layers || {};
  const selfMode = data.mode === 'self';
  if (!['loop', 'tool', 'app'].includes(policyLayer)) policyLayer = 'loop';
  let maps;
  if (catalog && catalog.tenant_id) {
    maps = buildPolicyMaps(catalog.agents, catalog.deployments, catalog.applications, catalog.members, catalog.mcp_servers);
  } else {
    let membersItems = [{user_id: me.id, username: me.username}];
    if (!selfMode && tenantId) {
      membersItems = (await get(`/api/tenants/${tenantId}/members`).catch(() => ({items: membersItems}))).items;
    }
    maps = buildPolicyMaps(agentsResp.items, deploymentsResp.items, appsResp.items, membersItems, mcpResp.items);
  }
  const domainTabs = ['loop', 'tool', 'app'].map(layer => {
    const meta = POLICY_LAYERS[layer];
    const ld = layers[layer] || {};
    const active = ld.active;
    const count = ((active && active.rules && active.rules.rules) || []).length;
    const setCount = (ld.sets || []).length;
    const sel = layer === policyLayer;
    return `<button type="button" role="tab" aria-selected="${sel}" class="policy-domain${sel ? ' active' : ''}" data-policy-tab="${layer}">
      <div class="policy-domain-top"><b>${esc(meta.name)}</b>${active ? `<span class="badge ok">基线 r${active.revision}</span>` : '<span class="badge gray">基线未配置</span>'}</div>
      <div class="small muted policy-domain-short">${esc(meta.short)} 策略域 · ${count} 条基线规则 · ${setCount} 个策略集</div>
      <div class="policy-domain-desc">${esc(meta.desc)}</div>
    </button>`;
  }).join('');
  const layerData = layers[policyLayer] || {};
  view.innerHTML = `<div id="policy-page">
    ${pageHead('策略与审批', selfMode
      ? '成员自助模式：在租户基线护栏下创建自己的策略集，并只为自己拥有的工作空间、智能体、Runtime、MCP 服务或外部应用绑定策略；租户基线不可编辑，资源策略不能放宽基线。'
      : '租户基线护栏 + 资源策略中心：按运行准入、工具与能力、外部应用接入三个策略域统一管理；资源可绑定独立版本化的策略集，按工作空间（用户）、智能体、Runtime、MCP 服务或外部应用精确生效。', '<button type="button" class="btn" id="policy-refresh">刷新</button>')}
    ${selfMode ? '<div class="notice policy-self-banner"><b>成员自助模式</b> · 租户基线由租户管理员维护（只读）；你可创建/编辑自己的策略集，并为自己拥有的资源绑定策略；租户管理员管理的绑定为只读。</div>' : ''}
    <div class="policy-guide-card">
      <div class="policy-guide-grid">
        <div><b>租户基线护栏</b><span>平台与租户基线规则约束全部资源，只能收紧；资源策略不能放宽基线。</span></div>
        <div><b>资源策略集</b><span>策略集独立版本化，可绑定到工作空间、智能体、Runtime、MCP 服务或外部应用；同一对象同域保留一个绑定。</span></div>
        <div><b>最严优先</b><span>基线规则与所有命中的资源策略同时评估：拒绝 &gt; 需人工审批 &gt; 允许；未命中默认允许。</span></div>
        <div><b>可解释与回切</b><span>决策记录命中的策略集、版本与适用对象；基线与策略集均可独立回切历史版本。</span></div>
      </div>
    </div>
    <div class="policy-domains" role="tablist" aria-label="策略域">${domainTabs}</div>
    ${['loop', 'tool', 'app'].map(layer => policyPanelHtml(layer, {layers, decisions: data.decisions || []}, maps, selfMode)).join('')}
  </div>`;
  $$('[data-policy-tab]').forEach(btn => btn.onclick = async () => {
    policyLayer = btn.dataset.policyTab;
    await renderPolicy();
  });
  $('#policy-refresh').onclick = () => renderPolicy();
  $$('[data-policy-edit]').forEach(btn => btn.onclick = () => {
    const layer = btn.dataset.policyEdit;
    openPolicyEditor(layer, layers[layer]?.active, maps);
  });
  $$('[data-policy-activate]').forEach(btn => btn.onclick = async () => {
    btn.disabled = true;
    try {
      await post('/api/policy/activate', {layer: btn.dataset.policyActivate, revision: Number(btn.dataset.revision)});
      toast('已回切策略版本');
      policyLayer = btn.dataset.policyActivate;
      await renderPolicy();
    } catch (e) { btn.disabled = false; }
  });
  $$('[data-policy-set-new]').forEach(btn => btn.onclick = () => {
    const layer = btn.dataset.policySetNew;
    openPolicyEditor(layer, null, maps, {createSet: true});
  });
  $$('[data-policy-set-meta]').forEach(btn => btn.onclick = () => {
    const layer = btn.dataset.layer;
    const set = (layers[layer]?.sets || []).find(x => x.id === btn.dataset.policySetMeta);
    if (set) openPolicySetMetaModal(layer, set);
  });
  $$('[data-policy-set-edit]').forEach(btn => btn.onclick = () => {
    const layer = btn.dataset.layer;
    const set = (layers[layer]?.sets || []).find(x => x.id === btn.dataset.policySetEdit);
    if (set) openPolicyEditor(layer, null, maps, {set});
  });
  ['loop', 'tool', 'app'].forEach(layer => initPolicyExplain(layer, maps));
  $$('[data-policy-set-versions]').forEach(btn => btn.onclick = () => {
    const layer = btn.dataset.layer;
    const set = (layers[layer]?.sets || []).find(x => x.id === btn.dataset.policySetVersions);
    if (set) openPolicySetVersions(layer, set);
  });
  $$('[data-policy-set-delete]').forEach(btn => btn.onclick = async () => {
    const layer = btn.dataset.layer;
    const set = (layers[layer]?.sets || []).find(x => x.id === btn.dataset.policySetDelete);
    if (!confirm(`删除策略集「${set?.name || btn.dataset.policySetDelete}」？仅未绑定的策略集可删除。`)) return;
    btn.disabled = true;
    try {
      await del(`/api/policy/sets/${btn.dataset.policySetDelete}`);
      toast('策略集已删除'); policyLayer = layer; await renderPolicy();
    } catch (e) { btn.disabled = false; }
  });
  $$('[data-policy-bind-new]').forEach(btn => btn.onclick = () => {
    const layer = btn.dataset.policyBindNew;
    openPolicyBindModal(layer, maps, layers[layer]?.sets || []);
  });
  $$('[data-policy-unbind]').forEach(btn => btn.onclick = async () => {
    if (!confirm('解除该资源策略绑定？解除后将只使用平台与租户基线/其他绑定。')) return;
    btn.disabled = true;
    try {
      await del(`/api/policy/bindings/${btn.dataset.policyUnbind}`);
      toast('已解除绑定'); policyLayer = btn.dataset.layer; await renderPolicy();
    } catch (e) { btn.disabled = false; }
  });
}

function auditActionLabel(action) {
  return ({
    'admin.user.create': '创建平台用户',
    'admin.user.password.reset': '重置平台用户密码',
    'admin.tenant.create': '创建租户',
    'tenant.user.create': '创建租户用户',
    'tenant.member.add': '添加租户成员',
    'tenant.member.role': '调整成员角色',
    'tenant.member.remove': '移除租户成员',
    'tenant.member.password.reset': '重置成员密码',
    'tenant.session.open': '登录租户',
    'tenant.session.switch': '切换租户',
    'policy.version.create': '保存基线策略版本',
    'policy.version.activate': '回切基线策略版本',
    'policy.set.create': '创建策略集',
    'policy.set.update': '编辑策略集信息',
    'policy.set.version.create': '保存策略集版本',
    'policy.set.version.activate': '回切策略集版本',
    'policy.set.delete': '删除策略集',
    'policy.binding.create': '绑定资源策略',
    'policy.binding.delete': '解除资源策略绑定',
    'tool.policy.deny': '策略拒绝工具调用',
    'tool.approval.request': '发起工具审批',
    'session.close': '关闭会话',
    'model_origin.create': '新增模型来源',
    'model_origin.state': '调整模型来源状态',
    'model_origin.delete': '删除模型来源',
    'application.credential.revoke': '撤销应用凭据',
    'endpoint.policy.deny': '策略拒绝外部访问'
  }[action] || action);
}

async function renderAdmin() {
  setCrumb('平台管理');
  if (!ME || !(ME.platform_admin || ME.role === 'admin')) {
    view.innerHTML = pageHead('平台管理', '仅平台管理员可用。', '') +
      '<div class="notice warn">当前账号不是平台管理员。租户成员与配额请使用「租户与成员」。</div>';
    return;
  }
  const [users, audit, originsResp, platformLimits] = await Promise.all([
    get('/api/admin/users'), get('/api/admin/audit'),
    get('/api/admin/model-origins').catch(() => ({items: []})),
    get('/api/admin/limits').catch(() => ({items: []})),
  ]);
  const userRows = users.items || [];
  const auditRows = audit.items || [];
  const originRows = originsResp.items || [];
  const platformLimitRows = platformLimits.items || [];
  view.innerHTML = pageHead('平台管理', '管理平台管理员账号、模型来源与平台级审计；租户、成员与配额在「租户与成员」中维护。',
    '<button class="btn primary" id="new-user">新建平台管理员</button>') +
    `<div class="card"><div class="row between"><h2>平台账号</h2><span class="badge gray">${userRows.length} 个账号</span></div>
      <div class="small muted" style="margin-bottom:10px">平台管理员可管理全部租户；日常业务用户请在「租户与成员」中创建。</div>
      <table class="table"><thead><tr><th>用户名</th><th>平台角色</th><th>所属租户</th><th>操作</th></tr></thead><tbody>${userRows.map(u => `<tr><td><b>${esc(u.username)}</b></td><td>${u.role === 'admin' ? '<span class="badge ok">平台管理员</span>' : '<span class="badge gray">普通用户</span>'}</td><td>${(u.tenants || []).length ? (u.tenants || []).map(t => esc(t.name) + '<span class="tiny muted">（' + (t.role === 'admin' ? '租户管理员' : '成员') + '）</span>').join('、') : '<span class="small muted">尚未加入租户</span>'}</td><td><div class="actions"><button class="btn small" data-admin-password="${esc(u.id)}" data-username="${esc(u.username)}">重置密码</button></div></td></tr>`).join('')}</tbody></table></div>
     <div class="card" style="margin-top:16px"><div class="row between"><h2>模型来源</h2><div class="actions"><span class="badge gray">${originRows.length} 个来源</span><button class="btn primary small" id="new-origin">新增模型来源</button></div></div>
       <div class="small muted" style="margin-bottom:10px">平台统一批准模型连接的 Base URL 来源；租户在「模型网关」只能从已批准来源中选择，无需修改部署环境变量。内置来源不可停用或删除。</div>
       ${originRows.length ? `<table class="table"><thead><tr><th>来源名称</th><th>Origin</th><th>状态</th><th>使用方</th><th>操作</th></tr></thead><tbody>${originRows.map(o => `<tr><td><b>${esc(o.name)}</b>${o.builtin ? ' <span class="badge gray">内置</span>' : ''}</td><td class="mono small">${esc(o.origin)}</td><td>${statusBadge(o.state)}</td><td>${o.connections ? `${o.connections} 个模型连接` : '<span class="small muted">未被引用</span>'}</td><td>${o.builtin ? '<span class="small muted">内置受保护</span>' : `<div class="actions">${o.state === 'ACTIVE' ? `<button class="btn small" data-origin-state="${esc(o.id)}" data-target="DISABLED" ${o.connections ? 'disabled title="仍被模型连接引用，需先删除连接"' : ''}>停用</button>` : `<button class="btn small" data-origin-state="${esc(o.id)}" data-target="ACTIVE">启用</button>`}<button class="btn small danger" data-origin-delete="${esc(o.id)}" ${o.connections ? 'disabled title="仍被模型连接引用，需先删除连接"' : ''}>删除</button></div>`}</td></tr>`).join('')}</tbody></table>` : empty('暂无模型来源。')}</div>
     <div class="card" style="margin-top:16px"><h2>平台运行限制默认值</h2>
       <div class="small muted" style="margin-bottom:10px">设置所有租户继承的平台默认值；保存后立即生效，租户管理员可在「租户与成员」中覆盖。</div>
       ${limitRowsHtml(platformLimitRows, 'platform-limit', true, false)}
       ${platformLimitRows.length ? '<div class="row" style="margin-top:10px"><button class="btn primary" id="platform-limits-save">保存平台限制</button></div>' : ''}
     </div>
     <div class="card" style="margin-top:16px"><div class="row between"><h2>平台审计</h2><span class="badge gray">最近 ${Math.min(auditRows.length, 20)} 条</span></div>
       ${auditRows.length ? `<table class="table"><thead><tr><th>操作</th><th>对象</th><th>时间</th></tr></thead><tbody>${auditRows.slice(0, 20).map(a => `<tr><td>${esc(auditActionLabel(a.action))}</td><td class="mono small">${esc(a.resource || '-')}</td><td>${new Date(a.created_at).toLocaleString()}</td></tr>`).join('')}</tbody></table>` : empty('暂无审计记录。')}</div>`;
  $('#new-user').onclick = () => {
    modal('新建平台管理员', `<p class="form-intro">创建可管理所有租户的平台管理员账号，创建后可使用用户名和密码登录。</p>
      <div class="field"><label for="nu-name">用户名</label><input class="input" id="nu-name" autocomplete="off" placeholder="例如：ops-admin"></div>
      <div class="formgrid"><div class="field"><label for="nu-password">初始密码</label><input class="input" id="nu-password" type="password" autocomplete="new-password" placeholder="至少 8 位"></div><div class="field"><label for="nu-password2">确认密码</label><input class="input" id="nu-password2" type="password" autocomplete="new-password" placeholder="再次输入初始密码"></div></div>`,
      '<button class="btn primary" id="nu-create">创建管理员</button>');
    $('#nu-create').onclick = async () => {
      const username = $('#nu-name').value.trim();
      const password = $('#nu-password').value;
      if (!username) return toast('请输入用户名');
      if (password.length < 8) return toast('初始密码至少 8 位');
      if (password !== $('#nu-password2').value) return toast('两次输入的密码不一致');
      const button = $('#nu-create'); button.disabled = true;
      try {
        await post('/api/admin/users', {username, role: 'admin', password});
        closeModal(); toast(`平台管理员 ${username} 已创建`);
        nav('admin');
      } catch (e) { button.disabled = false; }
    };
  };
  $('#new-origin').onclick = () => {
    modal('新增模型来源', `<p class="form-intro">添加平台批准的外部模型 Base URL 来源，租户创建模型连接时即可选择。仅支持精确 HTTPS Origin（如 https://api.deepseek.com）；可粘贴带 /v1 的地址，系统会自动归一为 Origin；内网、回环、元数据地址会被拒绝。</p>
      <div class="field"><label for="mo-name">来源名称</label><input class="input" id="mo-name" placeholder="例如：DeepSeek"></div>
      <div class="field"><label for="mo-origin">模型来源地址</label><input class="input" id="mo-origin" placeholder="https://api.deepseek.com"></div>`,
      '<button class="btn primary" id="mo-create">保存来源</button>');
    $('#mo-create').onclick = async () => {
      const name = $('#mo-name').value.trim();
      const origin = $('#mo-origin').value.trim();
      if (!name) return toast('请输入来源名称');
      if (!origin) return toast('请输入模型来源地址');
      const button = $('#mo-create'); button.disabled = true;
      try {
        await post('/api/admin/model-origins', {name, origin});
        closeModal(); toast('模型来源已添加');
        nav('admin');
      } catch (e) { button.disabled = false; toast(e.message); }
    };
  };
  $$('[data-origin-state]').forEach(b => b.onclick = async () => {
    b.disabled = true;
    try {
      await post(`/api/admin/model-origins/${b.dataset.originState}/state`, {state: b.dataset.target});
      toast(b.dataset.target === 'ACTIVE' ? '模型来源已启用' : '模型来源已停用');
      nav('admin');
    } catch (e) { b.disabled = false; toast(e.message); }
  });
  $$('[data-origin-delete]').forEach(b => b.onclick = async () => {
    if (!confirm('确认删除该模型来源？已停用的来源删除后不可恢复。')) return;
    b.disabled = true;
    try {
      await del(`/api/admin/model-origins/${b.dataset.originDelete}`);
      toast('模型来源已删除');
      nav('admin');
    } catch (e) { b.disabled = false; toast(e.message); }
  });
  if ($('#platform-limits-save')) $('#platform-limits-save').onclick = async () => {
    const updates = {};
    $$('[data-platform-limit]').forEach(input => { updates[input.dataset.platformLimit] = input.value === '' ? null : Number(input.value); });
    try { await post('/api/admin/limits', {updates}); toast('平台限制已保存'); nav('admin'); }
    catch (e) { toast(e.message); }
  };
  $$('[data-admin-password]').forEach(b => b.onclick = () => {
    modal(`重置密码 · ${b.dataset.username}`, `<p class="form-intro">为平台账号 <b>${esc(b.dataset.username)}</b> 设置新的登录密码；重置后现有登录会话将失效。</p>
      <div class="formgrid"><div class="field"><label for="ap-password">新密码</label><input class="input" id="ap-password" type="password" autocomplete="new-password" placeholder="至少 8 位"></div><div class="field"><label for="ap-password2">确认新密码</label><input class="input" id="ap-password2" type="password" autocomplete="new-password" placeholder="再次输入新密码"></div></div>`,
      '<button class="btn primary" id="ap-submit">重置密码</button>');
    $('#ap-submit').onclick = async () => {
      const password = $('#ap-password').value;
      if (password.length < 8) return toast('新密码至少 8 位');
      if (password !== $('#ap-password2').value) return toast('两次输入的密码不一致');
      const button = $('#ap-submit'); button.disabled = true;
      try {
        await post(`/api/admin/users/${b.dataset.adminPassword}/password`, {password});
        closeModal(); toast('密码已重置，现有会话已失效');
      } catch (e) { button.disabled = false; }
    };
  });
}

function initSidebarToggle() {
  const toggle = $('#sidebar-toggle');
  const app = $('#app');
  if (!toggle || !app) return;
  const apply = collapsed => {
    app.classList.toggle('sidebar-collapsed', collapsed);
    toggle.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
    toggle.setAttribute('aria-label', collapsed ? '展开导航' : '收起导航');
    toggle.title = collapsed ? '展开导航' : '收起导航';
  };
  let saved = '0';
  try { saved = localStorage.getItem('agentone_sidebar_collapsed') || '0'; } catch (e) {}
  apply(saved === '1');
  toggle.onclick = () => {
    const collapsed = !app.classList.contains('sidebar-collapsed');
    apply(collapsed);
    try { localStorage.setItem('agentone_sidebar_collapsed', collapsed ? '1' : '0'); } catch (e) {}
  };
}
function bindNav() {
  $$('[data-nav]').forEach(b => b.onclick = (e) => { e.preventDefault(); nav(b.dataset.nav, b.dataset.id || ''); });
}

async function completeLogin(token) {
  // The account token identifies the person.  The tenant session token
  // identifies the active tenant; the console always switches to a tenant
  // the account is a member of.
  const account = await authCall(token, '/api/me');
  ACCOUNT_TOKEN = token;
  sessionStorage.setItem(ACCOUNT_KEY, token);
  const tenants = account.tenants || [];
  const saved = localStorage.getItem(TENANT_KEY);
  const active = (tenants.find(t => t.id === saved)
    || tenants.find(t => t.id === account.tenant_id)
    || tenants[0] || {}).id;
  if (active) {
    try { await openTenant(token, active); }
    catch (err) {
      TOKEN = token; sessionStorage.setItem(TOKEN_KEY, token);
    }
  } else {
    TOKEN = token; sessionStorage.setItem(TOKEN_KEY, token);
  }
  await boot();
}

initSidebarToggle();
$('#login-form').onsubmit = async (e) => {
  e.preventDefault();
  const username = $('#login-username').value.trim();
  const password = $('#login-password').value;
  $('#login-error').textContent = '';
  if (!username || !password) { $('#login-error').textContent = '请输入用户名和密码'; return; }
  const button = $('#login-form .login-submit');
  button.disabled = true;
  try {
    const result = await authCall('', '/api/auth/login', {
      method: 'POST', body: JSON.stringify({username, password})
    });
    await completeLogin(result.token);
  } catch (err) { $('#login-error').textContent = err.message; }
  finally { button.disabled = false; }
};
$('#token-login-form').onsubmit = async (e) => {
  e.preventDefault();
  const token = $('#login-token').value.trim();
  if (!token) return;
  $('#token-login-error').textContent = '';
  try { await completeLogin(token); }
  catch (err) { $('#token-login-error').textContent = err.message; }
};
$('#logout').onclick = logout;
$$('.navitem').forEach(b => b.onclick = () => nav(b.dataset.route));
window.addEventListener('hashchange', () => { if (TOKEN) route(); });
if (TOKEN) boot();
if (!location.hash) history.replaceState(null, '', '#/overview');

function enhanceResourceForms() {
  const routeName = activeRoute().route;
  if (routeName === 'mcp') resourceCreateForm('#mcp-name', '注册外部 MCP 服务', '注册服务', ['#mcp-name','#mcp-url']);
  if (routeName === 'skills' && !activeRoute().param) resourceCreateForm('#sk-name', '新建技能', '新建技能', ['#sk-name','#sk-instructions']);
  if (routeName === 'knowledge' && !activeRoute().param) resourceCreateForm('#kb-name', '新建知识库', '新建知识库', ['#kb-name']);
  if (routeName === 'images' && !activeRoute().param) resourceCreateForm('#img-name', '新建镜像仓库', '新建仓库', ['#img-name']);
  if (routeName === 'models') resourceCreateForm('#mc-name', '新建模型连接', '新建模型连接', ['#mc-name','#mc-origin','#mc-model']);
  if (routeName === 'memory') resourceCreateForm('#mi-name', '新建 Memory 实例', '新建实例', ['#mi-name']);
  if (routeName === 'tools' && activeRoute().param) resourceCreateForm('#tv-kind', '新增工具定义版本', '新增版本', ['#tv-kind']);
  if (routeName === 'tools' && !activeRoute().param) resourceCreateForm('#tool-name', '新建工具定义', '新建工具', ['#tool-name']);
}
