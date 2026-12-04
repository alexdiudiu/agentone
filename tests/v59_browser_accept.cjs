/* Real API desktop acceptance. A synthetic user's token is read into memory only. */
const {chromium}=require(process.env.PLAYWRIGHT_MODULE || 'playwright-core');
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {execFileSync}=require('node:child_process');
const environment=process.argv[2] || 'preview';
assert(['preview','production'].includes(environment));
const base=`http://172.16.3.14:${environment==='preview'?30091:30088}`;
const fixture=JSON.parse(execFileSync('ssh',['-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','root@172.16.3.14',`cat /root/agentone-v59-release-20261204-01/${environment}-fixture.json`],{encoding:'utf8',stdio:['ignore','pipe','pipe']}));
const out=path.resolve(__dirname,'../output/playwright/v59-release-20261204',environment);
(async()=>{
 const browser=await chromium.launch({headless:true,...(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE?{executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE}:{})});
 try{
  const page=await browser.newPage({viewport:{width:1440,height:1000}}),errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(({token,origin})=>{if(location.origin===origin)sessionStorage.setItem('agentone_console_token',token);},{token:fixture.token,origin:base});
  const open=async hash=>{await page.goto('about:blank');await page.goto(base+'/#/'+hash);await page.locator('.pagehead').waitFor();};
  fs.mkdirSync(out,{recursive:true});
  await open('services/'+fixture.deployment_id+'?tab='+encodeURIComponent('候选版本'));
  await page.locator('#candidate-promote').waitFor();
  assert.equal(await page.locator('.navitem .ico').count(),0);
  assert.equal(await page.locator('aside').evaluate(e=>e.getBoundingClientRect().width),208);
  await page.screenshot({path:path.join(out,'candidate.png'),fullPage:true});
  await page.locator('#candidate-promote').click();
  await page.locator('#confirm-release').waitFor();
  assert.match(await page.locator('#modal-body').innerText(),/校验通过/);
  await page.screenshot({path:path.join(out,'preflight.png'),fullPage:true});
  await page.locator('[data-modal-close]').click();
  await page.getByRole('tab',{name:'发布记录',exact:true}).click();
  await page.locator('.detail-panel:not([hidden])').getByText('ROLLBACK',{exact:true}).waitFor();
  await page.screenshot({path:path.join(out,'releases.png'),fullPage:true});
  await open('sessions/'+fixture.sessions[2]);
  await page.locator('[data-evidence]').first().click();
  await page.locator('#modal-body').waitFor();
  assert.match(await page.locator('#modal-body').innerText(),/服务修订/);
  assert.match(await page.locator('#modal-body').innerText(),/资源释放/);
  await page.screenshot({path:path.join(out,'execution-evidence.png'),fullPage:true});
  await page.locator('[data-modal-close]').click();
  if(fixture.failure_turn_id){
    await open('sessions/'+fixture.sessions.at(-1));
    await page.locator('[data-evidence]').first().click();
    await page.locator('#modal-body').waitFor();
    assert.match(await page.locator('#modal-body').innerText(),/Agent相关失败/);
    await page.screenshot({path:path.join(out,'failure-evidence.png'),fullPage:true});
  }
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  assert.deepEqual(errors,[]);
  console.log('PASS '+environment+': real candidate/preflight/release history/execution evidence; desktop text navigation; no page errors');
 }finally{await browser.close();}
})().catch(e=>{console.error(e.message);process.exit(1);});
