'use strict';
(() => {
  const state={epoch:0,ids:[]};let editing=null,choiceEpoch=0;
  const section=node('section','panel');section.id='knowledge-library';
  const list=node('div','list'),detail=node('section'),form=node('form','panel');form.hidden=true;
  const title=document.createElement('input'),body=document.createElement('textarea');title.id='kb-title';title.maxLength=80;title.required=true;body.id='kb-text';body.maxLength=16000;body.rows=12;body.required=true;
  for(const [field,caption]of [[title,'文档标题'],[body,'纯文本或Markdown（最多16000 UTF-8字节）']]){const label=node('label','',caption);label.htmlFor=field.id;label.append(field);form.append(label);}
  const submit=node('button','','保存文档版本');submit.type='submit';form.append(submit,button('取消',()=>{form.hidden=true;},'secondary'));
  function edit(d=null,v=null){editing=d;title.value=v?.title||d?.title||'';body.value=v?.text||'';form.hidden=false;title.focus();}
  section.append(node('h2','','文档知识库'),node('p','small','显式固定文档版本，返回可核对的版本与段落出处。当前采用文本片段匹配，文档内容不会自动变成指令。'),button('新增文档',()=>edit()),button('刷新文档',()=>load(),'secondary'),form,list,detail);surfaces.library.append(section);
  const select=document.createElement('select');select.id='kb-selection';select.multiple=true;select.size=4;
  const label=node('label','','知识文档版本（最多4个）');label.htmlFor=select.id;label.append(select);
  const card=node('section','capability-card');card.append(node('h4','','文档检索'),label,node('p','small','选择后声明knowledge_search工具；需获文档检索授权并完成Harness预检。发布固定版本，删除源文档后停止读取。'));$('harness-config').append(card);
  const request=path=>api('/conversation/knowledge'+(path?'/'+path:''));const valid=e=>state.epoch===e&&!!user;
  async function choices(){const e=++choiceEpoch,identity=user;if(!identity)return;
    try{const docs=await request('');const sets=await Promise.all(docs.filter(d=>d.state==='ACTIVE').map(d=>request(d.id)));if(e!==choiceEpoch||user!==identity)return;select.replaceChildren();const seen=new Set();
      for(const d of sets)for(const v of d.versions){const option=new Option(v.title+' · v'+v.version,v.id);option.selected=state.ids.includes(v.id);select.add(option);seen.add(v.id);}
      for(const id of state.ids)if(!seen.has(id)){const option=new Option('原知识版本（不可读取）',id);option.selected=true;select.add(option);}
    }catch(error){if(e===choiceEpoch&&user===identity){select.replaceChildren();for(const id of state.ids){const option=new Option('原知识版本（加载失败）',id);option.selected=true;select.add(option);}}}
  }
  async function open(id){const e=++state.epoch;detail.replaceChildren(node('p','','正在读取文档…'));
    try{const d=await request(id);if(!valid(e))return;detail.replaceChildren(node('h3','',d.title),node('p','small','修订 '+d.revision+' · '+d.state));
      if(d.state==='ACTIVE'){
        detail.append(button('更新为新版本',async()=>{const v=await request('versions/'+d.versions[0].id);if(valid(e))edit(d,v);},'secondary'),button('删除文档及全部版本正文',()=>{const warning=node('div','warning');warning.append(node('p','','删除会阻止后续检索，并通过独立日志防止恢复旧备份重新暴露原文。已生成的会话、模型或文件副本需要另行清理。'),button('确认删除',()=>cMutation('knowledge/'+id+'/delete',{expected_revision:d.revision},load)),button('取消',()=>warning.remove(),'secondary'));detail.append(warning);},'text'));
        const query=document.createElement('input');query.id='kb-query';query.maxLength=256;const qlabel=node('label','','试检索（仅此文档最新版本）');qlabel.htmlFor=query.id;qlabel.append(query);detail.append(qlabel,button('检索并查看出处',()=>cMutation('knowledge/search',{version_ids:[d.versions[0].id],query:query.value},r=>{if(!valid(e))return;detail.querySelector('.kb-hits')?.remove();const hits=node('div','kb-hits');if(!r.matches.length)empty(hits,'没有匹配片段。');for(const m of r.matches)hits.append(node('p','small',m.title+' · v'+m.version+' · 第'+m.paragraph+'段 · '+m.version_id),node('pre','hl-config',m.excerpt));detail.append(hits);}), 'secondary'));
      }
      for(const v of d.versions)detail.append(row('版本 '+v.version,'摘要 '+v.content_sha256,d.state==='ACTIVE'?[button('查看原文',async()=>{const text=await request('versions/'+v.id);if(!valid(e))return;detail.querySelector('.kb-source')?.remove();detail.append(node('pre','kb-source hl-config',text.text));},'secondary')]:[]));
    }catch(error){if(valid(e))detail.replaceChildren(node('p','error-state',error.message),button('重试',()=>open(id),'secondary'));}
  }
  async function load(){const e=++state.epoch;if(!user)return;try{const docs=await request('');if(!valid(e))return;list.replaceChildren();detail.replaceChildren();if(!docs.length)empty(list,'尚无知识文档。');for(const d of docs)list.append(row(d.title,d.state+' · 修订 '+d.revision,[button('查看版本与检索',()=>open(d.id),'secondary')]));await choices();}catch(error){if(valid(e))list.replaceChildren(node('p','error-state',error.message),button('重试',load,'secondary'));}}
  select.onchange=()=>{state.ids=Array.from(select.selectedOptions,o=>o.value);};
  form.onsubmit=guard(async event=>{event.preventDefault();const d=editing;const payload={title:title.value,text:body.value};await cMutation(d?'knowledge/'+d.id+'/versions':'knowledge',d?{...payload,expected_revision:d.revision}:payload,async r=>{form.hidden=true;await open(r.id);await choices();});});
  (window.agentoneHarnessResources??=[]).push((selected)=>{if(state.ids.length){if(state.ids.length>4)throw new Error('最多选择4个知识版本');const cap=harnessUI.catalog?.capabilities.knowledge;if(cap?.state!=='implemented')throw new Error('知识检索服务尚未开放');selected.knowledge_version_ids=[...state.ids];selected.declaration.capabilities.push({capability_id:'knowledge',implementation_id:cap.implementation_id,operations:['search']});}});
  const beforeSelection=window.agentoneHarness.selection;window.agentoneHarness.selection=function(b){const selected=beforeSelection(b);if(state.ids.length&&!selected)throw new Error('知识检索需要显式Harness');return selected;};
  const beforeFill=dFill;dFill=function(d=null){beforeFill(d);state.ids=[...(d?.body?.harness?.knowledge_version_ids||[])];select.replaceChildren();select.disabled=!!d&&d.state!=='ACTIVE';choices();};
  const beforeLoad=cLoad;cLoad=async function(){await beforeLoad();if(user&&ui.page==='library')await load();else if(user&&ui.page==='editor')await choices();};window.agentoneConversation.load=cLoad;
  const beforeReset=cReset;cReset=function(){beforeReset();state.epoch++;choiceEpoch++;state.ids=[];editing=null;list.replaceChildren();detail.replaceChildren();form.reset();form.hidden=true;select.replaceChildren();};window.agentoneConversation.reset=cReset;
})();
