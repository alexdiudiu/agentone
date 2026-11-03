'use strict';
(() => {
  const state={epoch:0,cid:null,tid:null};
  const panel=node('section','runtime-panel');panel.id='rr-panel';panel.hidden=true;panel.setAttribute('aria-label','轮次运行关系');
  $('c-turns').after(panel);$('c-events').hidden=true;
  const states={QUEUED:'排队中',PROVISIONING:'准备环境',CREATING:'创建中',READY:'已就绪',RUNNING:'运行中',COLLECTING:'收集输出',SUCCEEDED:'成功',FAILED:'失败',CANCELED:'已取消',RELEASED:'已释放',RELEASING:'回收中',CLEANUP_FAILED:'回收失败',UNKNOWN:'结果待确认',INTENT:'已预留',RESERVED:'已预留',PENDING:'待确认',OK:'成功',DENIED:'已拒绝',OTHER:'未识别',TIMED_OUT:'超时'};
  const cleanup={WAITING:'尚未分配环境',NOT_ALLOCATED:'未分配资源',PENDING:'资源待回收',ATTENTION:'资源回收需关注',RELEASED:'账本已确认释放'};
  const reasons={USER_CANCELED:'用户取消',WORKER_STOPPED:'Worker 停止',LEASE_EXPIRED:'环境租约到期',EXECUTION_TIMEOUT:'任务超时',JOB_EXIT_NONZERO:'Guest 程序非零退出',WORKER_RESTARTED:'Worker 重启后终止未知任务',PROVIDER_ERROR:'环境服务异常',UNCLASSIFIED:'未分类异常'};
  const kinds={model:'模型',memory:'会话记忆',memory_longterm:'长期记忆',mcp:'MCP',mcp_remote:'远程 MCP',knowledge:'知识检索',mcp_business:'业务 MCP',allocation:'环境分配',managed:'能力工具'};
  const short=value=>typeof value==='string'?value.slice(-8):'未记录';
  function reset(){state.epoch++;state.cid=null;state.tid=null;panel.replaceChildren();panel.hidden=true;}
  function isCurrent(epoch,cid,tid){return epoch===state.epoch&&!!user&&state.cid===cid&&state.tid===tid&&ui.page==='experience'&&conversationState?.id===cid;}
  function references(title,data){
    const section=document.createElement('details');section.append(node('summary','',title));
    for(const [label,value]of data)if(value!==undefined&&value!==null)section.append(node('p','small',label+'：'+value));
    return section;
  }
  function resource(row,child){
    const card=node('article','runtime-resource');
    const purpose=child?(row.purpose==='browser'?'浏览器能力环境':row.purpose==='code'?'代码能力环境':'能力环境'):'主环境';
    const runtime={vm:'VM',microvm:'MicroVM',container:'Container'}[row.runtime_kind]||'未识别运行类型';
    card.append(node('h4','',purpose),node('p','',runtime+' · '+row.cpu+' CPU / '+row.memory_mb+' MiB'),node('p',row.cleanup_issue?'error-state':'',states[row.state]||'未识别状态'));
    if(child)card.append(node('p','small','所属主环境：'+short(row.parent_lease_id)));
    card.append(references('环境引用',[['Lease',row.id],['Provider',row.provider_id],['模板',row.template_id]]));return card;
  }
  function render(data){
    panel.replaceChildren();
    const header=node('div','section-heading');
    header.append(node('h3','','轮次运行关系'),button('刷新运行关系',()=>open(state.cid,state.tid),'secondary'),button('关闭运行关系',reset,'text'));panel.append(header);
    panel.append(node('p','small','持久账本快照，点击刷新读取最新记录。查询不会探测环境、回收资源或重新执行任务。'));
    const chain=node('div','runtime-chain');
    const origin=data.deployment_origin;
    chain.append(node('span','',origin?'服务 '+short(origin.deployment_id)+' · 此会话代次 '+origin.generation:'直接发布会话'),node('span','', '固定发布 '+short(data.publication_id)),node('span','','轮次 '+short(data.turn_id)));
    panel.append(chain,references('固定版本引用',[['Agent',data.product_id],['Agent 版本',data.version_id],['发布',data.publication_id],['执行',data.execution_id]]));
    const facts=node('div','runtime-facts');
    facts.append(node('p','','执行结果：'+(states[data.execution.state]||'未识别状态')),node('p',data.cleanup.state==='ATTENTION'?'error-state':'','资源回收：'+(cleanup[data.cleanup.state]||'状态未识别')));
    if(data.execution.has_error)facts.append(node('p','','原因：'+(reasons[data.execution.error_code]||'异常正文未公开')));
    if(data.execution.job?.exit_code!==null&&data.execution.job?.exit_code!==undefined)facts.append(node('p','small','作业退出码：'+data.execution.job.exit_code));
    const pending=data.cleanup.unreleased;
    facts.append(node('p','small','未释放：主环境 '+pending.main+' / 子环境 '+pending.children+'。任务状态与资源回收分别记录。'));panel.append(facts);
    const grid=node('div','runtime-grid');for(const r of data.main)grid.append(resource(r,false));for(const r of data.children)grid.append(resource(r,true));panel.append(grid);
    if(!data.main.length)empty(grid,'尚未记录主环境分配。');
    if(!data.children.length)panel.append(node('p','small','此轮没有子环境 lease 记录。'));
    if(data.resources_truncated)panel.append(node('p','warning','资源列表已截断：主环境共 '+data.cleanup.recorded_resources.main+'，子环境共 '+data.cleanup.recorded_resources.children+'；异常与未释放计数包含未展示的记录。'));
    panel.append(node('h4','','调用摘要 · '+data.call_count+' 条'));
    if(!data.calls.length){empty(panel,'尚无已记录的能力调用。');return;}
    const wrap=node('div','runtime-calls');wrap.setAttribute('tabindex','0');wrap.setAttribute('aria-label','能力调用摘要，可滚动');
    const table=node('table');const caption=node('caption','small','仅展示脱敏摘要，不包含工具参数、响应正文或日志。');table.append(caption);
    const head=node('thead'),tr=node('tr');for(const label of ['序号','能力 / 操作','状态','耗时']){const th=node('th','',label);th.scope='col';tr.append(th);}head.append(tr);table.append(head);
    const body=node('tbody');for(const c of data.calls){const r=node('tr');r.append(node('td','',c.seq),node('td','',(kinds[c.kind]||'其他能力')+(c.operation?' / '+c.operation:'')),node('td','',states[c.status]||'未识别状态'),node('td','',c.duration_ms===undefined?'—':c.duration_ms+' ms'));body.append(r);}table.append(body);wrap.append(table);panel.append(wrap);
    if(data.calls_truncated)panel.append(node('p','warning','仅展示前 '+data.calls.length+' 条摘要，共 '+data.call_count+' 条。'));
  }
  async function open(cid,tid){
    if(!user||ui.page!=='experience'||conversationState?.id!==cid)return;
    state.cid=cid;state.tid=tid;const epoch=++state.epoch;panel.hidden=false;$('ui-evidence').open=true;
    panel.replaceChildren(node('p','','正在读取运行关系…'),button('关闭运行关系',reset,'text'));
    try{
      const data=await api('/conversation/conversations/'+cid+'/turns/'+tid+'/runtime');if(!isCurrent(epoch,cid,tid))return;
      if(data.conversation_id!==cid||data.turn_id!==tid)throw new Error('运行关系响应与当前轮次不一致');render(data);
    }catch(error){if(isCurrent(epoch,cid,tid)&&error.name!=='AbortError')panel.replaceChildren(node('p','error-state',error.message),button('重试运行关系',()=>open(cid,tid),'secondary'),button('关闭运行关系',reset,'text'));}
  }
  function mountConversations(host,deploymentId,current){
    const accountGeneration=generation;let cursor=null,busy=false,started=false;const seen=new Set();
    const heading=node('h3','','关联会话');const items=node('div','list');const control=node('div','actions');const message=node('p','small');host.append(heading,items,message,control);
    const active=()=>!!user&&generation===accountGeneration&&host.isConnected&&current();
    async function load(){
      if(busy||!active())return;busy=true;control.replaceChildren();text(message,'正在读取关联会话…');
      try{
        const data=await api('/conversation/deployments/'+deploymentId+'/conversations'+(cursor===null?'':'?before='+cursor));if(!active())return;
        if(!started){items.replaceChildren();started=true;}
        for(const c of data.items)if(!seen.has(c.conversation_id)){seen.add(c.conversation_id);items.append(row('会话 '+short(c.conversation_id),'创建时代次 '+c.generation+' · 固定发布 '+short(c.publication_id)+' · '+({ACTIVE:'进行中',CLOSED:'已关闭',DELETED:'已清理'}[c.state]||c.state),[button('打开此会话',()=>cOpen(c.conversation_id),'secondary')]));}
        if(!seen.size)empty(items,'此服务尚无关联会话。通过 Endpoint 开始体验后会在这里记录。');
        text(message,data.has_more?'当前已展示 '+seen.size+' 个会话，还有更早记录。':'已展示 '+seen.size+' 个关联会话。');
        if(data.has_more){const next=String(data.next_cursor);if((typeof data.next_cursor==='number'&&!Number.isSafeInteger(data.next_cursor))||! /^[1-9][0-9]{0,18}$/.test(next)||BigInt(next)>=2n**63n||(cursor!==null&&BigInt(next)>=BigInt(cursor)))throw new Error('关联会话游标无效');cursor=next;control.append(button('加载更早会话',load,'secondary'));}
      }catch(error){if(active()&&error.name!=='AbortError'){text(message,error.message);control.replaceChildren(button('重试关联会话',load,'secondary'));}}
      finally{busy=false;}
    }
    load();
  }
  const beforeOpen=cOpen;cOpen=async function(id){if(state.cid&&state.cid!==id)reset();await beforeOpen(id);};
  const beforeReset=cReset;cReset=function(){beforeReset();reset();};window.agentoneConversation.reset=cReset;
  window.agentoneRuntimeRelations={open,mountConversations};
})();
