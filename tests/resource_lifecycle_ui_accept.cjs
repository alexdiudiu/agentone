/* Local real-browser lifecycle checks. All requests are intercepted fixture data. */
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || 'playwright-core');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const root = path.resolve(__dirname, '..');
const out = path.join(root, 'output/playwright/resource-lifecycle-20261123');
const id = n => `00000000-0000-0000-0000-${String(n).padStart(12, '0')}`;
(async () => {
  const browser = await chromium.launch({headless:true, ...(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE ? {executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE} : {})});
  try {
    const page = await browser.newPage({viewport:{width:1440,height:1000}});
    const errors = [], writes = [];
    page.on('pageerror', e => errors.push(e.message));
    const agent={id:id(1),name:'客户服务助手',runtime_kind:'cube',state:'ACTIVE'};
    const service={id:id(2),agent_id:agent.id,name:'客户服务',state:'ACTIVE',generation:1,active_version_id:id(6)};
    const app={id:id(3),name:'客服应用',state:'ACTIVE'};
    const skill={id:id(4),name:'退款处理',state:'ACTIVE',revision:1};
    const knowledge={id:id(5),title:'退款政策',state:'ACTIVE'};
    const pub={id:id(7),state:'ONLINE',version_id:id(6)};
    const session={id:id(8),agent_id:agent.id,version_id:id(6),state:'ACTIVE'};
    const resources={agents:[agent],deployments:[service],applications:[app],skills:[skill],knowledge:[knowledge],publications:[pub]};
    await page.route('**/*', async route => {
      const p = new URL(route.request().url()).pathname;
      const fulfill=(data,status=200)=>route.fulfill({status,contentType:'application/json',body:JSON.stringify(data)});
      if(p==='/')return route.fulfill({contentType:'text/html',body:fs.readFileSync(path.join(root,'agentone/web/console/index.html'),'utf8')});
      if(p.startsWith('/next/'))return route.fulfill({contentType:p.endsWith('.js')?'text/javascript':'text/css',body:fs.readFileSync(path.join(root,'agentone/web/console',path.basename(p)),'utf8')});
      if(route.request().method()!=='GET') {
        writes.push(p);
        const match=p.match(/^\/api\/(\w+)\/([^/]+)\/lifecycle$/);
        if(match){const [,kind,key]=match;const item=resources[kind].find(x=>x.id===key);const {action}=route.request().postDataJSON();
          if(action==='delete' && kind==='skills')return fulfill({error:'能力仍被草稿或不可变版本引用，不能删除；可保持下线'},409);
          item.state=action==='offline'?'OFFLINE':action==='restore'?(kind==='publications'?'ONLINE':'ACTIVE'):'DELETED';return fulfill({state:item.state});}
        if(p===`/api/sessions/${session.id}/close`){session.state='CLOSED';return fulfill({state:'CLOSED'});}
        throw new Error('Unexpected mutation: '+p);
      }
      if(p==='/api/me')return fulfill({username:'本地验收',role:'developer'});
      if(p==='/api/model-status')return fulfill({configured:false});
      if(p==='/api/mcp/service')return fulfill({name:'固定运行工具',state:'ACTIVE',tools:['runtime_info']});
      if(p===`/api/sessions/${session.id}`)return fulfill(session);
      if(p===`/api/deployments/${service.id}/revisions`)return fulfill({items:[{id:id(10),generation:1,version_seq:1,publication_id:pub.id,action:'CREATE',created_at:'2026-11-23T00:00:00Z'}, {id:id(11),generation:0,version_seq:1,publication_id:pub.id,action:'CREATE',created_at:'2026-11-23T00:00:00Z'}]});
      if(p.endsWith('/draft'))return fulfill({draft:{mode:'configured',system_prompt:'帮助用户',capabilities:{}}});
      if(p===`/api/agents/${agent.id}/versions`)return fulfill({items:[{id:id(6),seq:1,mode:'configured'}]});
      if(p===`/api/agents/${agent.id}/publications`)return fulfill({items:[pub]});
      if(p===`/api/agents/${agent.id}/deployments`)return fulfill({items:[service]});
      for(const [kind,items] of Object.entries(resources)){
        if(p===`/api/${kind}`)return fulfill({items:items.filter(x=>x.state!=='DELETED')});
        const item=items.find(x=>p===`/api/${kind}/${x.id}`);if(item)return fulfill(item);
      }
      return fulfill({items:[]});
    });
    await page.addInitScript(()=>sessionStorage.setItem('agentone_console_token','local-fixture-only'));
    const open=async hash=>{await page.goto('http://agentone.local/#/'+hash);await page.locator('.pagehead').waitFor();};
    const action=async(kind,name)=>{await page.locator(`[data-lifecycle-kind="${kind}"][data-lifecycle-action="${name}"]`).first().click();};
    const confirm=async()=>{await page.locator('#confirm-lifecycle').click();await page.locator('#confirm-lifecycle').waitFor({state:'detached'});};
    await open('agents');await action('agents','offline');assert.equal(writes.length,0);await page.locator('[data-modal-close]').click();assert.equal(writes.length,0);
    await action('agents','offline');await confirm();assert.equal(agent.state,'OFFLINE');await action('agents','restore');await confirm();assert.equal(agent.state,'ACTIVE');
    await open('services');await action('deployments','offline');await confirm();assert.equal(service.state,'OFFLINE');await open('services/'+service.id);assert(await page.locator('[data-rollback]').isDisabled());await action('deployments','restore');await confirm();
    await open('apps');await action('applications','offline');assert.match(await page.locator('#modal-body').innerText(),/撤销.*凭据/);await confirm();await open('apps/'+app.id);assert(await page.locator('#issue').isDisabled());assert(await page.locator('#bind').isDisabled());
    await open('skills');await action('skills','offline');await confirm();assert.equal(skill.state,'OFFLINE');await open('skills/'+skill.id);assert.equal(await page.locator('#skv-create').count(),0);assert.match(await page.locator('.notice.warn').innerText(),/已下线/);await open('skills');await action('skills','delete');await page.locator('#confirm-lifecycle').click();await page.locator('#lifecycle-error:not(.hidden)').waitFor();assert.match(await page.locator('#lifecycle-error').innerText(),/引用/);assert.equal(skill.state,'OFFLINE');assert(!(await page.locator('#confirm-lifecycle').isDisabled()));await page.locator('[data-modal-close]').click();await action('skills','restore');await confirm();assert.equal(skill.state,'ACTIVE');
    fs.mkdirSync(out,{recursive:true});await page.screenshot({path:path.join(out,'skills-lifecycle-desktop.png'),fullPage:true});
    await open('agents/'+agent.id+'?tab=versions');await action('publications','offline');await confirm();assert.equal(pub.state,'OFFLINE');await page.locator('[data-tab="versions"]').click();await action('publications','restore');await confirm();
    await open('agents');await action('agents','offline');await confirm();await open('agents/'+agent.id+'?tab=versions');assert(await page.locator('[data-deploy]').isDisabled());
    await open('sessions/'+session.id);await page.locator('#close-session').click();await page.locator('#confirm-close').click();await page.locator('#confirm-close').waitFor({state:'detached'});assert.equal(session.state,'CLOSED');assert(await page.locator('#send-turn').isDisabled());
    await page.setViewportSize({width:390,height:844});await open('apps');await action('applications','restore');await page.screenshot({path:path.join(out,'application-restore-mobile.png'),fullPage:true});await page.locator('[data-modal-close]').click();assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    assert.deepEqual(errors,[]);console.log('PASS: cancel without writes; all lifecycle UI kinds; stop/restore; reference refusal/retry; application disabled controls; session close; mobile; zero browser errors');
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exit(1)});
