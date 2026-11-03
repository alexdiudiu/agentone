// Component tests only: isolated DOM, no browser, HTTP or external application access.
const {test}=require('node:test'),assert=require('node:assert/strict'),{JSDOM}=require('jsdom'),vm=require('node:vm'),fs=require('node:fs'),path=require('node:path');
const tick=()=>new Promise(r=>setImmediate(r));
function setup(api){
 const dom=new JSDOM('<section id="library"></section><section id="harness-config"></section>',{runScripts:'outside-only'}),w=dom.window,ctx=dom.getInternalVMContext();w.testApi=api;
 vm.runInContext(`const $=id=>document.getElementById(id);let user={id:'alice'},activeDraft=null;const ui={page:'library'},surfaces={library:$('library')};const harnessUI={catalog:{capabilities:{knowledge:{state:'implemented',implementation_id:'knowledge-lexical-v1'},mcp_business:{state:'implemented',implementation_id:'business-policy-mcp-v1'}}}};
 function node(tag,cls,value){const n=document.createElement(tag);if(cls)n.className=cls;if(value!==undefined)n.textContent=value;return n;}function text(n,v){n.textContent=v;}function empty(n,v){n.append(node('p','',v));}function notify(v){window.notice=v;}
 function guard(fn){return async(...args)=>{try{await fn(...args);}catch(e){window.error=e.message;}};}function button(label,fn,cls){const b=node('button',cls,label);b.type='button';b.addEventListener('click',guard(fn));return b;}function row(t,s,actions){const n=node('article');n.append(node('strong','',t),node('small','',s),...actions);return n;}
 async function api(p,options){return window.testApi(p,options);}async function cMutation(p,body,cb){const r=await api('/conversation/'+p,{method:'POST',body});if(cb)await cb(r);return r;}let dFill=()=>{},cLoad=async()=>{},cReset=()=>{user=null;};window.agentoneConversation={};window.agentoneHarness={selection(body){const selected={declaration:{capabilities:[]}};for(const fn of window.agentoneHarnessResources||[])fn(selected,body);return selected;}};`,ctx);
 for(const name of ['skills','knowledge','business'])vm.runInContext(fs.readFileSync(path.join(__dirname,'../console/v2_static/'+name+'.js'),'utf8'),ctx);
 return {w,ctx,dom,close:()=>w.close(),run:s=>vm.runInContext(s,ctx),find:text=>Array.from(w.document.querySelectorAll('button')).find(b=>b.textContent===text)};
}
test('skill create sends plain fields and unsafe document text stays inert',async()=>{
 const sent=[];const s=setup(async(p,opts)=>{if(opts){sent.push([p,opts.body]);return {id:'skill-a'};}if(p.endsWith('/skills/skill-a/versions'))return [{id:'skillver-a',name:'test',version:1,state:'ACTIVE',content_sha256:'a'.repeat(64)}];if(p.endsWith('/document'))return {content:'<img src=x onerror=alert(1)>'};if(p.endsWith('/skills/skill-a'))return {id:'skill-a',name:'test',description:'Use this',instructions:'Steps',state:'ACTIVE',revision:0};return [];});
 s.find('新建技能').click();s.w.document.getElementById('sk-name').value='test';s.w.document.getElementById('sk-description').value='Use this';s.w.document.getElementById('sk-instructions').value='Steps';s.w.document.querySelector('#skills-library form').dispatchEvent(new s.w.Event('submit',{cancelable:true}));await tick();await tick();
 assert.deepEqual(JSON.parse(JSON.stringify(sent[0])),['/conversation/skills',{name:'test',description:'Use this',instructions:'Steps'}]);s.find('查看SKILL.md').click();await tick();assert.match(s.w.document.querySelector('pre').textContent,/<img/);assert.equal(s.w.document.querySelector('img'),null);s.close();
});
test('resource selection preserves pinned IDs and contributes explicit tools',async()=>{
 const s=setup(async p=>{if(p==='/conversation/skills')return [{id:'skill-a',name:'test',state:'ACTIVE'}];if(p.endsWith('/skill-a/versions'))return [{id:'skillver-a',name:'test',version:1,state:'ACTIVE'}];return [];});
 s.run("dFill({state:'ACTIVE',body:{harness:{skill_version_ids:['skillver-a'],knowledge_version_ids:['kversion-missing'],declaration:{capabilities:[{capability_id:'mcp_business'}]}}}})");await tick();await tick();
 const result=JSON.parse(s.run("JSON.stringify(window.agentoneHarness.selection({mode:'configured'}))"));assert.deepEqual(result.skill_version_ids,['skillver-a']);assert.deepEqual(result.knowledge_version_ids,['kversion-missing']);assert.deepEqual(result.declaration.capabilities.map(x=>x.capability_id),['knowledge','mcp_business']);assert.match(s.w.document.getElementById('kb-selection').textContent,/原知识版本/);s.close();
});
test('logout clears all private content and late responses cannot repopulate selectors',async()=>{
 const resolvers=[];const s=setup(()=>new Promise(r=>resolvers.push(r)));s.run("dFill({state:'ACTIVE',body:{harness:{skill_version_ids:['skillver-a'],knowledge_version_ids:['kversion-a'],declaration:{capabilities:[]}}}})");s.run('cReset()');for(const resolve of resolvers)resolve([]);await tick();await tick();assert.equal(s.w.document.getElementById('sk-selection').children.length,0);assert.equal(s.w.document.getElementById('kb-selection').children.length,0);assert.equal(s.w.document.getElementById('sk-instructions').value,'');s.close();
});
test('knowledge delete requires explicit inline confirmation before mutation',async()=>{
 const sent=[];const s=setup(async(p,opts)=>{if(opts){sent.push(p);return {state:'DELETED'};}if(p==='/conversation/knowledge')return [{id:'doc-a',title:'Policy',state:'ACTIVE'}];if(p.endsWith('/knowledge/doc-a'))return {id:'doc-a',title:'Policy',revision:0,state:'ACTIVE',versions:[{id:'kversion-a',title:'Policy',version:1,content_sha256:'a'}]};return [];});
 s.run('cLoad()');await tick();await tick();s.find('查看版本与检索').click();await tick();s.find('删除文档及全部版本正文').click();assert.equal(sent.length,0);s.find('取消').click();assert.equal(sent.length,0);s.find('删除文档及全部版本正文').click();s.find('确认删除').click();await tick();assert.deepEqual(sent,['/conversation/knowledge/doc-a/delete']);s.close();
});
test('business preflight displays the fixed policy identity and logout clears it',()=>{
 const s=setup(async()=>[]);s.run("harnessUI.review={business_mcp:{policy_id:'POLICY-VISIBLE',policy_version:'3',rules_sha256:'abcdef0123456789'}};window.dispatchEvent(new Event('agentone:harness-preview'))");
 assert.match(s.w.document.getElementById('harness-config').textContent,/POLICY-VISIBLE · 版本 3/);s.run('cReset()');assert.doesNotMatch(s.w.document.getElementById('harness-config').textContent,/POLICY-VISIBLE/);s.close();
});
