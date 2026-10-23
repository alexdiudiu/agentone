'use strict';
const $ = id => document.getElementById(id);
const terminal = new Set(['SUCCEEDED','FAILED','CANCELED','TIMED_OUT']);
const labels = {QUEUED:'排队中',PROVISIONING:'准备环境',RUNNING:'Agent 运行中',SUCCEEDED:'已完成',FAILED:'失败',CANCELED:'已取消',TIMED_OUT:'已超时',COLLECTING:'收集结果',CANCELLING:'正在取消'};
let state, selected, pending, polling = false, logged = false, historySignature = '';
try { pending = JSON.parse(sessionStorage.getItem('agentone_pending') || 'null'); } catch (_) { pending = null; }
function showError(message) { $('error').textContent = message || ''; $('error').hidden = !message; }
async function api(path, method='GET', body, key) {
  const headers = {'X-Console-Request':'1'};
  if(method !== 'GET') headers['Content-Type']='application/json';
  if(key) headers['Idempotency-Key']=key;
  let r;
  try { r = await fetch('/console/api'+path, {method,headers,body:body===undefined?undefined:JSON.stringify(body)}); }
  catch(_) { throw Object.assign(new Error('连接中断。若已提交，请用“重试确认原提交”核实，避免重复运行。'), {unknown:true}); }
  const d = await r.json();
  if(!r.ok) {
    if(r.status === 401 && path !== '/login') loggedOut();
    throw Object.assign(new Error(typeof d.detail === 'string'?d.detail:'请求参数无效，请检查后重试。'), {unknown:r.status>=500,status:r.status});
  }
  return d;
}
function loggedOut(){logged=false; $('shell').hidden=true; $('login').hidden=false; $('code').value='';}
function setPending(value){pending=value;if(value)sessionStorage.setItem('agentone_pending',JSON.stringify(value));else sessionStorage.removeItem('agentone_pending');}
function updateControls(){
 const busy=Boolean(pending || (state && state.workspace.busy));
 $('submit').disabled=busy; $('question').disabled=busy; $('runtime-fields').disabled=busy;
 $('retry').hidden=!pending; $('retry').disabled=false;
}
function renderState(){
 $('health').textContent=state.healthy?'● 服务就绪':'● 服务需要检查';
 $('session').textContent=state.session_id; $('version').textContent=state.agent.version;
 $('workspace').textContent='Revision '+state.workspace.revision+(state.workspace.busy?' · 使用中':' · 可用');
 $('workspace-value').textContent='已提交状态：'+JSON.stringify(state.workspace.value || {});
 $('memory').textContent=`${state.memory.document_count || 0} 条记忆 · ${state.memory.bytes || 0} bytes`;
 const signature=JSON.stringify(state.executions);
 if(signature!==historySignature){
 historySignature=signature;
 $('history').replaceChildren();
 if(!state.executions.length) $('history').textContent='还没有运行记录。回到工作台发起第一个任务。';
 for(const item of state.executions){
  const row=document.createElement('button'); row.className='history-row';
  const title=document.createElement('strong');title.textContent=new Date(item.created_at*1000).toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false});
  const info=document.createElement('span'); info.textContent=(labels[item.state]||item.state)+' · '+item.id.slice(-8);
  row.append(title,info); row.onclick=()=>{selected=item.id; view('work'); refresh().catch(e=>showError(e.message));};
  $('history').append(row);
 }
 }
 if(state.history_limit_reached) showError('此实验 Session 已达 100 条历史显示上限，请联系维护者开启新的体验 Session。');
 updateControls();
}
function renderExecution(d){
 $('empty').hidden=true;$('execution').hidden=false;
 $('execution-id').textContent=d.id; $('status').textContent=labels[d.state]||d.state;
 $('cancel').hidden=terminal.has(d.state);$('cancel').disabled=Boolean(d.cancel_requested);if(d.cancel_requested&&!terminal.has(d.state))$('status').textContent='正在取消';
 $('phase').textContent=terminal.has(d.state)?(d.resources_released?'运行已结束，环境资源已回收。':'运行已结束，正在回收环境，请稍候。'):'环境与依赖准备完成后，Agent 将调用真实模型和 MCP。阶段定时更新，不模拟模型逐字输出。';
 if(d.error)$('phase').textContent=d.error;
 $('events').replaceChildren();
 const phaseNames={COLLECTING:'收集结果',WORKSPACE_RESULT:'工作区已提交',QUEUED:'已排队',PLAN_SELECTED:'环境已选择',PROVISIONING:'准备环境',LEASE_READY:'环境就绪',BACKEND_EVIDENCE:'隔离验证',DEPENDENCY_PROGRESS:'加载依赖',DEPENDENCY_READY:'依赖就绪',RUNNING:'开始运行',SUCCEEDED:'任务完成',FAILED:'任务失败',LEASE_RELEASING:'回收环境',LEASE_RELEASED:'环境已回收',CANCEL_REQUESTED:'请求取消',CANCELED:'已取消'};
 const unique=[...new Set(d.events.map(x=>x.call?`${x.call.op} · ${x.call.status}${x.call.duration_ms===undefined?'':' · '+x.call.duration_ms+'ms'}`:(phaseNames[x.kind]||x.kind)))];
 for(const name of unique){const el=document.createElement('span');el.textContent=name;$('events').append(el);}
 $('answer').textContent=d.result?(d.result.final_content||[]).filter(x=>x.type==='text').map(x=>x.text).join('\n'):'';
 $('continuity').textContent=d.result?`Workspace 读取次数 ${d.result.previous_workspace_runs} → 本次写入 ${d.result.runs}。Memory 上次读取证据：${JSON.stringify(d.result.previous_memory)}（该次执行时的读取结果）。`:'';
 $('evidence').textContent=d.result?JSON.stringify(d.result.trace,null,2):'任务成功后展示真实调用证据。';
}
async function refresh(){
 if(!logged||polling)return;polling=true;
 try{
  state=await api('/state');renderState();
  if(!selected&&state.executions.length)selected=state.executions[0].id;
  if(selected)renderExecution(await api('/executions/'+encodeURIComponent(selected)));
 }finally{polling=false;}
}
async function submitPending(){
 if(!pending)return;
 $('retry').disabled=true;showError('');
 try{
  const d=await api('/run','POST',pending.body,pending.key);
  selected=d.id;setPending(null);await refresh();
 }catch(e){
  // Definite rejections clear the pending request. Network/5xx keeps original key+body.
  if(!e.unknown)setPending(null);
  showError(e.message);
 }finally{updateControls();}
}
function view(name){$('work-view').hidden=name!=='work';$('history-view').hidden=name!=='history';$('author-view').hidden=name!=='author';for(const item of ['work','history','author'])$('nav-'+item).classList.toggle('active',name===item);$('page-title').textContent=name==='work'?'Agent 工作台':name==='history'?'运行记录':'我的 Agent';if(name==='author')authorLoad().catch(e=>authorMessage(e.message));}
$('login-form').onsubmit=async e=>{e.preventDefault();$('login-button').disabled=true;$('login-error').textContent='';try{await api('/login','POST',{code:$('code').value});$('code').value='';await enter();}catch(e){$('login-error').textContent=e.message;}finally{$('login-button').disabled=false;}};
async function enter(){logged=true;$('login').hidden=true;$('shell').hidden=false;await refresh();if(pending)showError('发现待确认提交。请点击“重试确认原提交”，会使用原幂等键核实。');}
$('run-form').onsubmit=async e=>{e.preventDefault();if(pending||!state)return;const question=$('question').value.trim();if(!question)return;const bytes=crypto.getRandomValues(new Uint8Array(16));const key='web-'+Array.from(bytes,x=>x.toString(16).padStart(2,'0')).join('');setPending({key,body:{runtime_kind:document.querySelector('input[name=runtime]:checked').value,question,expected_workspace_revision:state.workspace.revision}});updateControls();await submitPending();};
$('retry').onclick=submitPending;
$('cancel').onclick=async()=>{if(!selected)return;$('cancel').disabled=true;try{await api('/executions/'+selected+'/cancel','POST',{});await refresh();}catch(e){showError(e.message);$('cancel').disabled=false;}};
$('logout').onclick=async()=>{try{await api('/logout','POST',{});loggedOut();}catch(e){showError(e.message);}};
$('nav-work').onclick=()=>view('work');$('nav-history').onclick=()=>view('history');
setInterval(()=>{if(logged)refresh().catch(e=>showError(e.message));},1800);
api('/auth').then(d=>d.authenticated?enter():loggedOut()).catch(()=>loggedOut());

$('nav-author').onclick=()=>view('author');
