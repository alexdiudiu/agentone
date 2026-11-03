'use strict';
// Application artifacts reuse the existing owner-scoped mutation journal.
(() => {
  const root='harness-definitions';
  const state={epoch:0,selected:null,definition:null,version:null};
  const surface=surfaces.library;
  const toolbar=node('div','actions');
  const createButton=button('从已保存草稿创建',()=>editDefinition());
  toolbar.append(createButton,button('刷新应用库',()=>load(),'secondary'));
  const notice=node('p','small','应用库仅对当前账户可见。复用配置会创建新 Agent 草稿，文件、会话、长期记忆空间和授权需各自配置。');
  const list=node('div','list');list.id='hl-list';list.setAttribute('aria-label','私有 Harness 定义');
  const detail=node('section','panel');detail.id='hl-detail';detail.hidden=true;
  const edit=node('form','panel');edit.id='hl-form';edit.hidden=true;
  const heading=node('h2');
  function input(labelText,id,maximum,textarea=false){
    const label=node('label','',labelText),control=document.createElement(textarea?'textarea':'input');
    control.id=id;control.maxLength=maximum;label.htmlFor=id;label.append(control);edit.append(label);return control;
  }
  edit.append(heading);
  const name=input('Harness 名称','hl-name',80);name.required=true;
  const description=input('说明','hl-description',512,true);
  const sourceLabel=node('label','','配置来源：已保存的 Agent 草稿');sourceLabel.htmlFor='hl-source';
  const source=document.createElement('select');source.id='hl-source';source.required=true;sourceLabel.append(source);edit.append(sourceLabel);
  const sourceHint=node('p','small');sourceHint.id='hl-source-hint';
  const submit=node('button','','保存应用定义');submit.type='submit';submit.id='hl-save';
  const cancel=button('取消',()=>{edit.hidden=true;});
  edit.append(sourceHint,node('p','small','保存定义不发布版本，也不执行任务。更新定义不会改写既有版本或已经创建的 Agent。'));
  const editActions=node('div','actions');editActions.append(submit,cancel);edit.append(editActions);
  surface.append(toolbar,notice,edit,list,detail);
  let editing=null;
  const valid=epoch=>epoch===state.epoch&&!!user;
  const request=path=>api('/conversation/'+root+(path?'/'+path:''));
  function renderList(definitions){
    list.replaceChildren();
    if(!definitions.length)empty(list,'还没有 Harness 定义。先保存一个 Agent 草稿，再将配置保存到应用库。');
    for(const d of definitions){
      const r=row(d.name,(d.state==='ARCHIVED'?'已归档':'可复用')+' · 定义修订 '+d.revision+(d.description?' · '+d.description:''),[button('查看定义与版本',()=>open(d.id),'secondary')]);
      r.dataset.definitionId=d.id;list.append(r);
    }
  }
  async function load(){
    if(!user)return;
    const epoch=++state.epoch;
    try{
      const definitions=await request('');if(!valid(epoch))return;
      renderList(definitions);
      if(state.selected&&edit.hidden)await open(state.selected,state.version);
    }catch(e){
      if(!valid(epoch)||e.name==='AbortError')return;
      detail.replaceChildren();detail.hidden=true;
      list.replaceChildren(node('p','error-state',e.message),button('重试加载',load,'secondary'));
    }
  }
  async function open(id,versionId=null){
    const epoch=++state.epoch;state.selected=id;
    detail.hidden=false;detail.replaceChildren(node('p','','正在加载定义与版本…'));
    try{
      const [d,versions]=await Promise.all([request(id),request(id+'/versions')]);
      if(!valid(epoch))return;
      state.definition=d;state.version=null;edit.hidden=true;
      detail.replaceChildren(node('h2','',d.name),node('p','',d.description||'暂无说明'),node('p','small',(d.state==='ARCHIVED'?'已归档':'可复用')+' · 当前定义修订 '+d.revision));
      if(d.state==='ACTIVE'){
        const actions=node('div','actions');
        actions.append(button('从草稿更新定义',()=>editDefinition(d),'secondary'),button('发布当前定义版本',()=>cMutation(root+'/'+d.id+'/versions',{expected_revision:d.revision},async v=>{await open(d.id,v.id);notify('应用版本已固定；尚未创建或运行 Agent。');}),'secondary'),button('归档定义',async()=>{
          if(!confirm('归档后不能再发布版本或创建新 Agent，已有版本与 Agent 保留。确认归档？'))return;
          await cMutation(root+'/'+d.id+'/archive',{expected_revision:d.revision},async()=>{await load();notify('定义已归档。');});
        },'text'));
        detail.append(actions);
      }
      detail.append(node('h3','','不可变版本'));
      if(!versions.length)empty(detail,'尚未发布版本。发布当前定义后，可以按版本创建独立的 Agent。');
      for(const v of versions){
        const r=row('版本 '+v.version+' · '+v.name,'来自定义修订 '+v.definition_revision+' · 摘要 '+v.content_sha256.slice(0,12),[button('查看此版本',()=>showVersion(v.id,d,epoch),'secondary')]);
        r.dataset.versionId=v.id;detail.append(r);
      }
      const viewer=node('section','hl-version');viewer.id='hl-version';detail.append(viewer);
      if(versionId)await showVersion(versionId,d,epoch);
    }catch(e){
      if(!valid(epoch)||e.name==='AbortError')return;
      detail.replaceChildren(node('p','error-state',e.message),button('重试',()=>open(id),'secondary'));
    }
  }
  function configuration(v){
    const disclosure=document.createElement('details');disclosure.append(node('summary','','查看此版本的配置（只读）'));
    const b=v.body;
    disclosure.append(node('p','small',(b.mode==='configured'?'配置式 · 标准 Loop':'代码式 · 自带 Loop')+' · '+b.dependency_profile+' · '+b.policy.runtime_kind));
    const pre=node('pre','hl-config',JSON.stringify({system:b.system,policy:b.policy,harness:b.harness||null},null,2));disclosure.append(pre);
    if(b.source_b64){const code=document.createElement('details');code.append(node('summary','','Python 代码（只读）'),node('pre','hl-config',new TextDecoder().decode(Uint8Array.from(atob(b.source_b64),c=>c.charCodeAt(0)))));disclosure.append(code);}
    return disclosure;
  }
  async function showVersion(id,d,epoch){
    state.version=id;
    const viewer=$('hl-version');viewer.replaceChildren(node('p','','正在读取版本…'));
    try{
      const v=await request('versions/'+id);
      if(!valid(epoch)||state.version!==id)return;
      viewer.replaceChildren(node('h3','','版本 '+v.version+' · '+v.name),node('p','small','内容摘要 '+v.content_sha256),configuration(v));
      if(d.state!=='ACTIVE'){viewer.append(node('p','','定义已归档，此版本仅供查看。'));return;}
      const form=node('form','hl-instance');form.id='hl-instance';
      const label=node('label','','新 Agent 名称');label.htmlFor='hl-instance-name';
      const field=document.createElement('input');field.id='hl-instance-name';field.required=true;field.maxLength=80;field.value=v.body.name;label.append(field);
      const create=node('button','','从此版本创建 Agent');create.id='hl-instantiate';create.type='submit';
      form.append(label,node('p','small','新建的是独立草稿。需要自行预检、配置长期记忆空间并发布，不会自动运行。'),create);
      form.onsubmit=guard(async event=>{
        event.preventDefault();const chosenName=field.value.trim();if(!chosenName)throw new Error('请填写新 Agent 名称');
        await cMutation(root+'/versions/'+v.id+'/instances',{name:chosenName},async result=>{
          const draft=await api('/conversation/drafts/'+result.id);dFill(draft);notify('已创建独立 Agent 草稿，请检查配置并完成预检与发布。');
        });
      });viewer.append(form);
    }catch(e){if(valid(epoch)&&state.version===id&&e.name!=='AbortError')viewer.replaceChildren(node('p','error-state',e.message),button('重试读取版本',()=>showVersion(id,d,epoch),'secondary'));}
  }
  function updateHint(){
    const draft=(window.consoleDrafts||[]).find(d=>d.id===source.value);
    text(sourceHint,draft?'将复制「'+draft.name+'」当前已保存配置。编辑器中未保存的修改不会被复制。':'请先创建并保存 Agent 草稿。');submit.disabled=!draft;
  }
  source.onchange=updateHint;
  async function editDefinition(d=null,chosenDraft=null){
    await dLoad();
    editing=d;edit.hidden=false;heading.textContent=d?'从已保存草稿更新定义':'从已保存草稿创建 Harness';
    name.value=d?.name||chosenDraft?.name||'';description.value=d?.description||'';
    source.replaceChildren();for(const draft of window.consoleDrafts||[])if(draft.state==='ACTIVE')source.add(new Option(draft.name+' · 修订 '+draft.revision,draft.id));
    if(chosenDraft)source.value=chosenDraft.id;
    submit.textContent=d?'更新定义':'保存应用定义';updateHint();name.focus();
  }
  edit.onsubmit=guard(async event=>{
    event.preventDefault();const savedId=source.value;const target=editing;
    const fields={name:name.value.trim(),description:description.value};
    if(!fields.name||!savedId)throw new Error('填写名称并选择已保存草稿');
    const draft=await api('/conversation/drafts/'+savedId);
    if(draft.state!=='ACTIVE')throw new Error('所选草稿已归档或删除，请刷新后重选');
    const shown=(window.consoleDrafts||[]).find(d=>d.id===savedId);
    if(!shown||shown.revision!==draft.revision)throw new Error('来源草稿已变化，请重新打开表单后选择');
    const path=target?root+'/'+target.id+'/updates':root;
    const body={...fields,body:draft.body,...(target?{expected_revision:target.revision}:{})};
    await cMutation(path,body,async result=>{edit.hidden=true;await open(result.id);notify(target?'定义已更新；旧版本和已有 Agent 保持不变。':'定义已保存。发布版本后即可复用。');});
  });
  const save=node('div','hl-editor-tools');save.id='hl-editor-tools';save.hidden=true;
  const origin=node('p','small');origin.id='hl-origin';
  save.append(button('保存为 Harness',async()=>{
    if(!activeDraft||draftDirty)throw new Error('请先保存当前草稿，再保存为 Harness');
    const draft=activeDraft;navigate('library');await load();await editDefinition(null,draft);
  },'secondary'),origin);editor.prepend(save);
  const fillBefore=dFill;dFill=function(d=null){
    fillBefore(d);save.hidden=!d;save.querySelector('button').disabled=!d||d.state!=='ACTIVE';origin.replaceChildren();
    if(d?.harness_origin){const o=d.harness_origin;origin.append(document.createTextNode('来源：Harness 版本 '+o.version+'。后续草稿编辑独立保存。 '),button('查看来源版本',async()=>{if(draftDirty)throw new Error('请先保存当前草稿');navigate('library');await load();await open(o.definition_id,o.harness_version_id);},'text'));}
  };
  const beforeLoad=cLoad;cLoad=async function(){await beforeLoad();if(user&&ui.page==='library')await load();};window.agentoneConversation.load=cLoad;
  const beforeReset=cReset;cReset=function(){beforeReset();state.epoch++;state.selected=null;state.definition=null;state.version=null;editing=null;list.replaceChildren();detail.replaceChildren();detail.hidden=true;edit.reset();source.replaceChildren();edit.hidden=true;origin.replaceChildren();save.hidden=true;};window.agentoneConversation.reset=cReset;
  window.agentoneHarnessLibrary={load};
})();
