// UI contracts: an unrelated draft save must not silently upgrade an MCP binding.
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(require('node:path').join(__dirname,'../agentone/web/console/app.js'),'utf8');
const start=source.indexOf('function mcpBindingForSave('),end=source.indexOf('function componentActions(',start);
assert(start>=0 && end>start);
const context=vm.createContext({});vm.runInContext(source.slice(start,end),context);
const save=context.mcpBindingForSave;
const pinned=[{server_id:'crm',tools:['lookup','read'],catalog_sha256:'old-catalog',tool_version_ids:['old-1','old-2']}];
const serial=x=>JSON.parse(JSON.stringify(x));
assert.deepEqual(serial(save('crm',['read','lookup'],pinned)),{server_id:'crm',tools:['lookup','read'],catalog_sha256:'old-catalog',tool_version_ids:['old-1','old-2']});
assert.deepEqual(serial(save('crm',['lookup','read'],pinned,true)),{server_id:'crm',tools:['lookup','read']});
assert.deepEqual(serial(save('crm',['lookup'],pinned)),{server_id:'crm',tools:['lookup']});
assert.deepEqual(serial(save('other',['lookup'],pinned)),{server_id:'other',tools:['lookup']});
assert.deepEqual(serial(save('crm',['lookup'],[{server_id:'crm',tools:['lookup']}])),{server_id:'crm',tools:['lookup']});
const result=save('crm',['lookup','read'],pinned);result.tool_version_ids.push('other');
assert.equal(pinned[0].tool_version_ids.length,2);
const agentStart=source.indexOf('async function renderAgent(');
const capsAt=source.indexOf('const caps = draft.capabilities',agentStart);
const boundAt=source.indexOf('const boundToolIds = caps.tool_version_ids',agentStart);
assert(agentStart>=0 && capsAt>agentStart && boundAt>capsAt,
  'boundToolIds must be declared after caps');
const toolsAt=source.indexOf('const tools = caps.tools',agentStart);
const optionAt=source.indexOf('const sandboxOptionById',agentStart);
const slotAt=source.indexOf('let sandboxSlotIds',agentStart);
assert(toolsAt>agentStart && optionAt>toolsAt && slotAt>optionAt,
  'sandbox slot state must be declared after tools and options');
console.log('PASS: preserve fixed MCP bindings, explicit refresh, selection changes, legacy bindings, immutable inputs; Agent caps declared before use');
