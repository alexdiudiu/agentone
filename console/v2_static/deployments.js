'use strict';
(() => {
  const surface=surfaces.services,state={epoch:0,selected:null};
  const request=path=>api('/conversation/deployments'+(path?'/'+path:''));
  const toolbar=node('div','actions');
  toolbar.append(button('创建部署服务',()=>createForm()),button('刷新服务',()=>cLoad(),'secondary'));
  const notice=node('p','small','服务固定调用入口与发布版本。启用仅表示允许接入，不代表环境健康或 VM 常驻；停用不停止在途任务，也不下线原 Agent。');
  const list=node('div','list');list.id='ds-list';list.setAttribute('aria-label','私有部署服务');
  const detail=node('section','panel');detail.id='ds-detail';detail.hidden=true;
  const form=node('form','panel');form.id='ds-form';form.hidden=true;
  form.append(node('h2','','创建私有部署服务'));
  const nameLabel=node('label','','服务名称');nameLabel.htmlFor='ds-name';
  const name=document.createElement('input');name.id='ds-name';name.required=true;name.maxLength=80;nameLabel.append(name);
  const pubLabel=node('label','','正式发布版本');pubLabel.htmlFor='ds-publication';
  const pubSelect=document.createElement('select');pubSelect.id='ds-publication';pubSelect.required=true;pubLabel.append(pubSelect);
  const hint=node('p','small');const submit=node('button','','创建服务');submit.type='submit';submit.id='ds-create';
  const actions=node('div','actions');actions.append(submit,button('取消',()=>{form.hidden=true;}));
  form.append(nameLabel,pubLabel,hint,node('p','small','创建服务不执行任务。后续从 Endpoint 创建会话，再提交消息。'),actions);
  surface.append(toolbar,notice,form,list,detail);
  const valid=epoch=>epoch===state.epoch&&!!user;
  const publications=()=>window.consoleData?.pubs||[];
  const eligible=p=>p.state==='ONLINE'&&(!p.release||p.release.purpose==='publish');
  function publicationLabel(p){return (p.name||'Agent')+' · '+(p.release?'草稿修订 '+p.release.draft_revision:'代码版本 '+p.version_id.slice(-8))+' · '+p.id.slice(-8);}
  async function createForm(){
    await cLoad();form.hidden=false;name.value='';pubSelect.replaceChildren();
    for(const p of publications().filter(eligible))pubSelect.add(new Option(publicationLabel(p),p.id));
    submit.disabled=!pubSelect.options.length;
    text(hint,pubSelect.options.length?'仅列出当前账户已上线的正式发布。':'暂无可部署发布，请先保存 Agent 并发布正式版本。');name.focus();
  }
  form.onsubmit=guard(async event=>{
    event.preventDefault();const chosenName=name.value.trim(),publication=pubSelect.value;
    if(!chosenName||!publication)throw new Error('填写服务名称并选择正式发布');
    await cMutation('deployments',{name:chosenName,publication_id:publication},async d=>{form.hidden=true;await open(d.id);notify('部署服务已创建，尚未执行任务。');});
  });
  async function load(){
    if(!user)return;
    const epoch=++state.epoch;
    try{
      const definitions=await request('');if(!valid(epoch))return;
      list.replaceChildren();
      if(!definitions.length)empty(list,'还没有部署服务。先发布一个 Agent，再创建固定调用入口。');
      for(const d of definitions){const r=row(d.name,(d.state==='ENABLED'?'接入已启用':'接入已停用')+' · 当前代次 '+d.generation,[button('管理服务',()=>open(d.id),'secondary')]);r.dataset.deploymentId=d.id;list.append(r);}
      if(state.selected)await open(state.selected);
    }catch(e){if(valid(epoch)&&e.name!=='AbortError'){detail.replaceChildren();detail.hidden=true;list.replaceChildren(node('p','error-state',e.message),button('重试加载',load));}}
  }
  function confirmAction(message,label,action){
    detail.querySelector('.ds-confirm')?.remove();
    const panel=node('section','ds-confirm');panel.setAttribute('role','group');panel.setAttribute('aria-label','确认服务变更');
    const buttons=node('div','actions');
    const confirm=button(label,async()=>{confirm.disabled=true;try{await action();}finally{if(panel.isConnected)confirm.disabled=false;}});
    buttons.append(confirm,button('取消变更',()=>panel.remove(),'secondary'));
    panel.append(node('h3','','确认服务变更'),node('p','',message),buttons);detail.prepend(panel);confirm.focus();
  }
  function switchTarget(d,pub,rollback=false){
    confirmAction((rollback?'回退':'切换')+'只影响之后创建的会话，已有会话继续原发布。将选择 '+pub.slice(-8)+'。',rollback?'确认回退':'确认切换',()=>
      cMutation('deployments/'+d.id+'/targets',{expected_revision:d.revision,publication_id:pub},async()=>{await open(d.id);notify('目标已固定为新代次，已有会话未改动。');}));
  }
  async function open(id){
    const epoch=++state.epoch;state.selected=id;detail.hidden=false;
    detail.replaceChildren(node('p','','正在读取部署服务…'));
    try{
      const [d,history]=await Promise.all([request(id),request(id+'/generations')]);if(!valid(epoch))return;
      const online=publications().filter(p=>eligible(p)&&p.product_id===d.product_id);
      const target=publications().find(p=>p.id===d.publication_id);
      detail.replaceChildren(node('h2','',d.name),node('p','',(d.state==='ENABLED'?'接入已启用':'接入已停用')+' · 当前代次 '+d.generation+' · 管理修订 '+d.revision),node('h3','','固定 Endpoint 路径'),node('pre','ds-path',d.endpoint_path),node('p','small','此路径由 Provider 提供，需要已有 owner 范围身份和调用授权；不公开凭据。'),node('p','','当前目标：'+(target?publicationLabel(target):d.publication_id)));
      if(!target||!eligible(target))detail.append(node('p','warning','当前发布不可接入。可选择同 Agent 的已上线正式发布，或先恢复原发布。'));
      const controls=node('div','actions');
      controls.append(button(d.state==='ENABLED'?'停用服务接入':'恢复服务接入',()=>{
        confirmAction(d.state==='ENABLED'?'停用此 Endpoint 的新会话和新轮次。在途任务继续，原 Agent 不下线。':'恢复此 Endpoint 接入，目标发布与能力仍需通过检查。',d.state==='ENABLED'?'确认停用':'确认恢复',()=>
          cMutation('deployments/'+d.id+'/status',{expected_revision:d.revision,enabled:d.state!=='ENABLED'},()=>open(d.id)));
      },'secondary'));
      const experience=button('通过 Endpoint 开始体验',()=>cMutation('endpoints/'+d.id+'/conversations',{},async c=>{await cOpen(c.conversation_id);notify('服务会话已创建，发送消息后才会执行任务。');}),'secondary');
      experience.disabled=d.state!=='ENABLED'||!target||!eligible(target);controls.append(experience);detail.append(controls);
      const targetLabel=node('label','','切换到同 Agent 的正式发布');targetLabel.htmlFor='ds-target';
      const select=document.createElement('select');select.id='ds-target';
      for(const p of online.filter(p=>p.id!==d.publication_id))select.add(new Option(publicationLabel(p),p.id));
      targetLabel.append(select);
      const change=button('切换目标版本',()=>switchTarget(d,select.value),'secondary');change.disabled=!select.options.length;
      detail.append(targetLabel,change,node('p','small','切换与回退形成新代次，已有会话保持创建时的发布版本。'),node('h3','','不可变部署代次'));
      for(const g of history){
        const revert=button('回退到此发布',()=>switchTarget(d,g.publication_id,true),'text');
        revert.disabled=g.publication_id===d.publication_id||!online.some(p=>p.id===g.publication_id);
        const r=row('代次 '+g.generation+(g.generation===d.generation?' · 当前':''),'发布 '+g.publication_id+' · 摘要 '+g.content_sha256.slice(0,12),[revert]);r.dataset.generation=String(g.generation);detail.append(r);
      }
      const related=node('section','service-conversations');detail.append(related);window.agentoneRuntimeRelations?.mountConversations(related,d.id,()=>valid(epoch)&&ui.page==='services');
    }catch(e){if(valid(epoch)&&e.name!=='AbortError')detail.replaceChildren(node('p','error-state',e.message),button('重试读取',()=>open(id)));}
  }
  const originNotice=node('p','small');originNotice.id='ds-conversation-origin';originNotice.hidden=true;expHeader.after(originNotice);
  const beforeOpen=cOpen;cOpen=async function(id){
    await beforeOpen(id);if(!window.agentoneRouteIsCurrent(id)||conversationState?.id!==id)return;
    if(location.hash!=='#conversation='+id)history.replaceState(null,'','#conversation='+id);
    const origin=conversationState.deployment_origin;originNotice.hidden=!origin;
    text(originNotice,origin?'服务：'+origin.name+' · 此会话固定代次 '+origin.generation+' · '+(origin.state==='ENABLED'?'接入已启用':'接入已停用')+'。新轮次仍通过原 Endpoint 提交。':'');
    if(origin?.state==='DISABLED'){$('c-send-button').disabled=true;text($('c-state'),'服务接入已停用，可查看历史；在途任务可以停止。');}
  };
  const beforeLoad=cLoad;cLoad=async function(){await beforeLoad();if(user&&ui.page==='services')await load();};window.agentoneConversation.load=cLoad;
  const beforeReset=cReset;cReset=function(){beforeReset();state.epoch++;state.selected=null;list.replaceChildren();detail.replaceChildren();detail.hidden=true;form.reset();pubSelect.replaceChildren();form.hidden=true;text(originNotice,'');originNotice.hidden=true;};window.agentoneConversation.reset=cReset;
  window.agentoneDeployments={load};
})();
