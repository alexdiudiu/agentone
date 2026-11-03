// Isolated DOM component tests: no browser session, network or running app access.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const {JSDOM}=require('jsdom');
const vm=require('node:vm');
const fs=require('node:fs');
const path=require('node:path');
const script=fs.readFileSync(path.join(__dirname,'../console/v2_static/runtime_relations.js'),'utf8');
function dto(overrides={}){return {conversation_id:'conv-a',turn_id:'turn-a',execution_id:'exec-a',product_id:'agent-a',version_id:'version-a',publication_id:'pub-a',deployment_origin:{deployment_id:'deploy-a',generation:1},execution:{state:'FAILED',has_error:true,error_code:'JOB_EXIT_NONZERO',job:{exit_code:7}},cleanup:{state:'RELEASED',unreleased:{main:0,children:0},recorded_resources:{main:1,children:0}},main:[{id:'lease-a',runtime_kind:'vm',purpose:'agent',cpu:1,memory_mb:768,state:'RELEASED',provider_id:'provider-a',template_id:'template-a'}],children:[],calls:[{seq:1,kind:'model',status:'OK',duration_ms:12}],call_count:1,resources_truncated:false,calls_truncated:false,...overrides};}
function setup(api,withDeployments=false){
 const dom=new JSDOM('<details id="ui-evidence"><div id="c-turns"></div><pre id="c-events"></pre></details><section id="service-host"></section><section id="service-surface"></section><div id="exp-header"></div>',{runScripts:'outside-only',url:'https://isolated.test/'});
 const w=dom.window;w.testApi=api;const ctx=dom.getInternalVMContext();
 vm.runInContext(`const $=id=>document.getElementById(id);let user={id:'alice'},generation=1,conversationState={id:'conv-a'};const ui={page:'experience'};
 function node(tag,cls,value){const e=document.createElement(tag);if(cls)e.className=cls;if(value!==undefined)e.textContent=value;return e;}
 function text(e,value){e.textContent=value;}function guard(fn){return async(...a)=>{try{await fn(...a);}catch(e){window.testError=e;}};}
 function button(label,fn,kind='secondary'){const b=node('button',kind,label);b.type='button';b.addEventListener('click',guard(fn));return b;}
 function row(title,subtitle,actions=[]){const r=node('div','row');r.append(node('strong','',title),node('small','',subtitle),...actions);return r;}
 function empty(host,value){host.append(node('p','empty',value));}async function api(path){return window.testApi(path);}
 let cOpen=async id=>{conversationState={id};ui.page='experience';};let cReset=()=>{user=null;generation++;conversationState=null;};window.agentoneConversation={reset:cReset};`,ctx);
 if(withDeployments){
  vm.runInContext(`const surfaces={services:document.getElementById('service-surface')};const expHeader=document.getElementById('exp-header');let cLoad=async()=>{};const notify=()=>{};const cMutation=async()=>{throw new Error('Unexpected mutation');};window.agentoneRouteIsCurrent=id=>ui.page==='experience'&&conversationState?.id===id;window.consoleData={pubs:[{id:'pub-a',name:'Agent',version_id:'v-a',product_id:'agent-a',state:'ONLINE'},{id:'pub-b',name:'Agent',version_id:'v-b',product_id:'agent-a',state:'ONLINE'}]};`,ctx);
  vm.runInContext(fs.readFileSync(path.join(__dirname,'../console/v2_static/deployments.js'),'utf8'),ctx);
 }
 vm.runInContext(script,ctx);
 return {dom,w,ctx,api:w.agentoneRuntimeRelations,panel:w.document.getElementById('rr-panel'),host:w.document.getElementById('service-host'),close:()=>w.close()};
}
const tick=async()=>{for(let i=0;i<3;i++)await new Promise(setImmediate);};
function button(root,label){const b=[...root.querySelectorAll('button')].find(x=>x.textContent===label);assert.ok(b,'Missing button '+label);return b;}
function defer(){let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b;});return {promise,resolve,reject};}

test('shows failure independently of released resources and escapes dynamic references',async()=>{
 const s=setup(async()=>dto({version_id:'<img src=x onerror=window.pwned=1>'}));try{
  await s.api.open('conv-a','turn-a');assert.match(s.panel.textContent,/执行结果：失败/);assert.match(s.panel.textContent,/账本已确认释放/);assert.match(s.panel.textContent,/Guest 程序非零退出/);assert.match(s.panel.textContent,/作业退出码：7/);
  assert.equal(s.panel.querySelectorAll('img,script').length,0);assert.equal(s.w.pwned,undefined);assert.match(s.panel.textContent,/<img/);assert.equal(s.w.document.querySelector('#ui-evidence').open,true);
 }finally{s.close();}
});
test('waiting without resources is not presented as cleanup success',async()=>{
 const s=setup(async()=>dto({execution:{state:'QUEUED',has_error:false,job:null},cleanup:{state:'WAITING',unreleased:{main:0,children:0},recorded_resources:{main:0,children:0}},main:[],calls:[],call_count:0}));try{
  await s.api.open('conv-a','turn-a');assert.match(s.panel.textContent,/排队中/);assert.match(s.panel.textContent,/尚未分配环境/);assert.doesNotMatch(s.panel.textContent,/账本已确认释放/);assert.match(s.panel.textContent,/尚无已记录/);
 }finally{s.close();}
});
test('unknown child cleanup and truncated records remain explicit',async()=>{
 const s=setup(async()=>dto({cleanup:{state:'ATTENTION',unreleased:{main:0,children:1},recorded_resources:{main:1,children:101}},children:[{id:'child',parent_lease_id:'lease-a',purpose:'browser',runtime_kind:'container',cpu:2,memory_mb:832,state:'UNKNOWN',cleanup_issue:true}],resources_truncated:true,calls_truncated:true,call_count:120}));try{
  await s.api.open('conv-a','turn-a');assert.match(s.panel.textContent,/资源回收需关注/);assert.match(s.panel.textContent,/浏览器能力环境/);assert.match(s.panel.textContent,/所属主环境：lease-a/);assert.match(s.panel.textContent,/子环境共 101/);assert.match(s.panel.textContent,/仅展示前 1 条摘要，共 120/);
 }finally{s.close();}
});
test('late first turn cannot replace a more recently selected turn',async()=>{
 const first=defer(),second=defer();const s=setup(p=>p.includes('turn-a')?first.promise:second.promise);try{
  const a=s.api.open('conv-a','turn-a'),b=s.api.open('conv-a','turn-b');second.resolve(dto({turn_id:'turn-b',execution_id:'exec-current'}));await b;first.resolve(dto({execution_id:'exec-stale'}));await a;
  assert.match(s.panel.textContent,/exec-current/);assert.doesNotMatch(s.panel.textContent,/exec-stale/);
 }finally{s.close();}
});
test('changing conversation or logging out clears and invalidates pending content',async()=>{
 const delayed=defer();const s=setup(()=>delayed.promise);try{
  const pending=s.api.open('conv-a','turn-a');await vm.runInContext("cOpen('conv-b')",s.ctx);assert.equal(s.panel.hidden,true);
  s.w.agentoneConversation.reset();vm.runInContext("user={id:'bob'};generation++;conversationState={id:'conv-b'}",s.ctx);
  delayed.resolve(dto());await pending;assert.equal(s.panel.hidden,true);assert.equal(s.panel.textContent,'');
 }finally{s.close();}
});
test('closing while loading prevents an eventual response from reopening',async()=>{
 const delayed=defer();const s=setup(()=>delayed.promise);try{
  const pending=s.api.open('conv-a','turn-a');button(s.panel,'关闭运行关系').click();delayed.resolve(dto());await pending;assert.equal(s.panel.hidden,true);assert.equal(s.panel.textContent,'');
 }finally{s.close();}
});
test('mismatched response offers a retry instead of showing another turn',async()=>{
 let n=0;const calls=[];const s=setup(async p=>{calls.push(p);return ++n===1?dto({conversation_id:'foreign'}):dto();});try{
  await s.api.open('conv-a','turn-a');assert.match(s.panel.textContent,/响应与当前轮次不一致/);button(s.panel,'重试运行关系').click();await tick();assert.match(s.panel.textContent,/执行结果：失败/);
  assert.equal(calls.length,2);assert.ok(calls.every(p=>p==='/conversation/conversations/conv-a/turns/turn-a/runtime'));
 }finally{s.close();}
});
test('pagination preserves a large integer cursor and deduplicates overlapping items',async()=>{
 const calls=[];const item=id=>({conversation_id:id,generation:1,publication_id:'pub-a',state:'CLOSED'});
 const s=setup(async p=>{calls.push(p);return calls.length===1?{items:[item('conv-1'),item('conv-2')],has_more:true,next_cursor:'9007199254740994'}:{items:[item('conv-2'),item('conv-3')],has_more:false,next_cursor:null};});try{
  vm.runInContext("ui.page='services'",s.ctx);s.api.mountConversations(s.host,'deploy-a',()=>true);await tick();button(s.host,'加载更早会话').click();await tick();
  assert.equal(s.host.querySelectorAll('.row').length,3);assert.equal(calls[1],'/conversation/deployments/deploy-a/conversations?before=9007199254740994');assert.match(s.host.textContent,/已展示 3 个关联会话/);
 }finally{s.close();}
});
test('pagination retry retains the failed cursor and a disconnected view does not paint',async()=>{
 const calls=[];const s=setup(async p=>{calls.push(p);if(calls.length===2)throw new Error('temporary failure');return calls.length===1?{items:[],has_more:true,next_cursor:'2'}:{items:[{conversation_id:'conv-1',generation:1,publication_id:'pub-a',state:'ACTIVE'}],has_more:false};});try{
  s.api.mountConversations(s.host,'deploy-a',()=>true);await tick();button(s.host,'加载更早会话').click();await tick();assert.match(s.host.textContent,/temporary failure/);
  button(s.host,'重试关联会话').click();await tick();assert.equal(calls[1],calls[2]);assert.equal(s.host.querySelectorAll('.row').length,1);
 }finally{s.close();}
});
test('late relationship list cannot paint after identity change',async()=>{
 const d=defer();const s=setup(()=>d.promise);try{
  s.api.mountConversations(s.host,'deploy-a',()=>true);s.w.agentoneConversation.reset();d.resolve({items:[{conversation_id:'PRIVATE-ID',generation:1,publication_id:'PRIVATE-PUB',state:'ACTIVE'}],has_more:false});await tick();assert.doesNotMatch(s.host.textContent,/PRIVATE/);
 }finally{s.close();}
});
test('invalid or rounded cursors cannot silently request the wrong page',async()=>{
 const s=setup(async()=>({items:[],has_more:true,next_cursor:9007199254740994}));try{
  s.api.mountConversations(s.host,'deploy-a',()=>true);await tick();assert.match(s.host.textContent,/游标无效/);assert.equal([...s.host.querySelectorAll('button')].some(b=>b.textContent==='加载更早会话'),false);
 }finally{s.close();}
});
test('an invalid current-view guard makes no associated-list request',async()=>{
 let calls=0;const s=setup(async()=>{calls++;return {};});try{s.api.mountConversations(s.host,'deploy-a',()=>false);await tick();assert.equal(calls,0);}finally{s.close();}
});

test('actual service controller mounts associated sessions and opens the fixed old session',async()=>{
 const service={id:'deploy-a',name:'Private service',product_id:'agent-a',publication_id:'pub-b',generation:2,revision:1,state:'ENABLED',endpoint_path:'/agentone/v4/endpoints/deploy-a'};
 const calls=[];const s=setup(async p=>{calls.push(p);if(p==='/conversation/deployments')return [service];if(p.endsWith('/generations'))return [{generation:2,publication_id:'pub-b',content_sha256:'b'.repeat(64)},{generation:1,publication_id:'pub-a',content_sha256:'a'.repeat(64)}];if(p.endsWith('/conversations'))return {items:[{conversation_id:'conv-old',generation:1,publication_id:'pub-a',state:'ACTIVE'}],has_more:false};return service;},true);
 try{
  vm.runInContext("ui.page='services'",s.ctx);await s.w.agentoneDeployments.load();button(s.w.document.getElementById('ds-list'),'管理服务').click();await tick();
  const detail=s.w.document.getElementById('ds-detail');assert.match(detail.textContent,/当前代次 2/);assert.match(detail.textContent,/创建时代次 1/);assert.ok(calls.includes('/conversation/deployments/deploy-a/conversations'));
  button(detail,'打开此会话').click();await tick();assert.equal(vm.runInContext('conversationState.id',s.ctx),'conv-old');
  s.w.agentoneConversation.reset();assert.equal(detail.textContent,'');assert.equal(s.w.document.getElementById('ds-list').textContent,'');
 }finally{s.close();}
});
test('actual service controller invalidates an associated-page response when leaving the view',async()=>{
 const delayed=defer();const service={id:'deploy-a',name:'Service',product_id:'agent-a',publication_id:'pub-b',generation:2,revision:1,state:'ENABLED',endpoint_path:'/agentone/v4/endpoints/deploy-a'};
 const s=setup(async p=>p==='/conversation/deployments'?[service]:p.endsWith('/generations')?[]:p.endsWith('/conversations')?delayed.promise:service,true);
 try{
  vm.runInContext("ui.page='services'",s.ctx);await s.w.agentoneDeployments.load();button(s.w.document.getElementById('ds-list'),'管理服务').click();await tick();
  vm.runInContext("ui.page='agents'",s.ctx);delayed.resolve({items:[{conversation_id:'DO-NOT-PAINT',generation:1,publication_id:'pub-a',state:'ACTIVE'}],has_more:false});await tick();assert.doesNotMatch(s.w.document.getElementById('ds-detail').textContent,/DO-NOT-PAINT/);
 }finally{s.close();}
});
