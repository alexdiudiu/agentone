// Local browser evidence only. Every network request is intercepted.
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || 'playwright-core');
const root = path.resolve(__dirname, '../../..');
const out = path.join(root, 'output/playwright/v48-v54-review-20261202');
const skill = {id:'11111111-1111-1111-1111-111111111111', name:'本地评审技能', state:'ACTIVE', revision:1};
const version = {id:'22222222-2222-2222-2222-222222222222', seq:1, state:'ACTIVE', created_at:'2026-12-02T00:00:00Z'};
(async () => {
  const browser = await chromium.launch({headless:true, executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE});
  try {
    const page = await browser.newPage({viewport:{width:1440,height:1000}});
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.route('**/*', async route => {
      const request = route.request();
      const p = new URL(request.url()).pathname;
      if (request.method() !== 'GET') throw new Error('Unexpected write: '+p);
      if (p === '/') return route.fulfill({contentType:'text/html', body:fs.readFileSync(path.join(root,'agentone/web/console/index.html'),'utf8')});
      if (p.startsWith('/next/')) return route.fulfill({contentType:p.endsWith('.js')?'text/javascript':'text/css', body:fs.readFileSync(path.join(root,'agentone/web/console',path.basename(p)),'utf8')});
      let data = {items:[]};
      if (p === '/api/me') data = {username:'local-review',role:'user'};
      if (p === '/api/model-status') data = {configured:false};
      if (p === '/api/skills') data = {items:[skill]};
      if (p === `/api/skills/${skill.id}/versions`) data = {items:[version]};
      if (p === `/api/skills/${skill.id}/versions/${version.id}`) data = {...version,skill_id:skill.id,name:skill.name,instructions:'本地测试',parameters:{},files:[],checksum:'test-only'};
      return route.fulfill({json:data});
    });
    await page.addInitScript(() => sessionStorage.setItem('agentone_console_token','test-only-placeholder'));
    await page.goto('http://agentone.local/#/skills');
    await page.locator('[data-sk-open]').waitFor();
    const listButtons = await page.locator('#view button').allTextContents();
    await page.locator('[data-sk-open]').click();
    await page.locator('#sk-back').waitFor();
    const detailButtons = await page.locator('#view button').allTextContents();
    const lifecycleButtons = await page.locator('[data-lifecycle-kind="skills"]').count();
    fs.mkdirSync(out,{recursive:true});
    await page.screenshot({path:path.join(out,'skill-lifecycle-missing.png'),fullPage:true});
    assert.equal(lifecycleButtons,0);
    assert(![...listButtons,...detailButtons].some(s => /下线|恢复|删除/.test(s)));
    assert.deepEqual(errors,[]);
    console.log(JSON.stringify({observed_defect:'no_skill_lifecycle_controls',listButtons,detailButtons,lifecycleButtons,browser_errors:errors.length}));
  } finally {await browser.close();}
})().catch(e => {console.error(e);process.exitCode=1;});
