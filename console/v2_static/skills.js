'use strict';
// Skill instructions remain inert text; versions are selected explicitly.
(() => {
  const state={epoch:0,selected:null,ids:[]};
  const section=node('section','panel');section.id='skills-library';
  const list=node('div','list'),detail=node('section'),form=node('form','panel');form.hidden=true;
  const name=document.createElement('input'),description=document.createElement('textarea'),instructions=document.createElement('textarea');
  let editing=null;
  for(const [field,label,id,max] of [[name,'技能名称（小写字母、数字及单连字符）','sk-name',64],[description,'用途与触发条件','sk-description',1024],[instructions,'技能步骤（Markdown纯文本，最多8000字节）','sk-instructions',8000]]){
    field.id=id;field.required=true;field.maxLength=max;const l=node('label','',label);l.htmlFor=id;l.append(field);form.append(l);
  }
  instructions.rows=10;const submit=node('button','','保存技能');submit.type='submit';
  form.append(submit,button('取消',()=>{form.hidden=true;},'secondary'));
  function edit(d=null){editing=d;name.value=d?.name||'';description.value=d?.description||'';instructions.value=d?.instructions||'';form.hidden=false;name.focus();}
  section.append(node('h2','','Skills 技能库'),node('p','small','仅当前账户可见。发布版本后可装入标准Loop；技能提供任务步骤，不授予工具权限。'),button('新建技能',()=>edit()),button('刷新技能',()=>load(),'secondary'),form,list,detail);surfaces.library.append(section);
  const select=document.createElement('select');select.id='sk-selection';select.multiple=true;select.size=4;
  const label=node('label','','装配技能版本（标准Loop，最多3个）');label.htmlFor=select.id;label.append(select);
  const selectionPanel=node('section','capability-card');selectionPanel.append(node('h4','','Skills'),label,node('p','small','多选固定版本；更新技能不会改写已有发布。正文与系统提示合并后最多4096字节，发布时再次校验。'));
  $('harness-config').append(selectionPanel);
  const request=path=>api('/conversation/skills'+(path?'/'+path:''));
  const valid=e=>e===state.epoch&&!!user;
  function confirmation(host,message,action){
    host.querySelector('.sk-confirm')?.remove();const p=node('div','sk-confirm warning');
    p.append(node('p','',message),button('确认',action),button('取消',()=>p.remove(),'secondary'));host.append(p);
  }
  async function open(id){
    const e=++state.epoch;state.selected=id;detail.replaceChildren(node('p','','正在加载技能…'));
    try{
      const [d,versions]=await Promise.all([request(id),request(id+'/versions')]);if(!valid(e))return;
      detail.replaceChildren(node('h3','',d.name),node('p','',d.description),node('p','small','修订 '+d.revision+' · '+d.state));
      if(d.state==='ACTIVE')detail.append(button('编辑技能',()=>edit(d),'secondary'),button('发布固定版本',()=>cMutation('skills/'+id+'/versions',{expected_revision:d.revision},async()=>{await open(id);await choices();}),'secondary'),button('归档技能',()=>confirmation(detail,'归档阻止新装配，已有发布保留。',()=>cMutation('skills/'+id+'/archive',{expected_revision:d.revision},load)),'text'));
      for(const v of versions){
        const card=node('article','panel');card.append(node('strong','','版本 '+v.version+' · '+v.state),node('small','','摘要 '+v.content_sha256));
        card.append(button('查看SKILL.md',async()=>{const doc=await request('versions/'+v.id+'/document');if(!valid(e)||!card.isConnected)return;card.querySelector('pre')?.remove();card.append(node('pre','hl-config',doc.content));},'secondary'));
        if(v.state==='ACTIVE')card.append(button('撤销此版本',()=>confirmation(card,'撤销不可逆，会阻止使用此版本的新任务和后续能力调用，历史内容仍可查看。',()=>cMutation('skills/versions/'+v.id+'/revoke',{},async()=>{await open(id);await choices();})),'text'));
        detail.append(card);
      }
    }catch(error){if(valid(e))detail.replaceChildren(node('p','error-state',error.message),button('重试',()=>open(id),'secondary'));}
  }
  async function load(){
    const e=++state.epoch;if(!user)return;
    try{const items=await request('');if(!valid(e))return;list.replaceChildren();detail.replaceChildren();
      if(!items.length)empty(list,'尚无技能。保存任务方法并发布版本后，可在Agent编辑器中装配。');
      for(const d of items)list.append(row(d.name,d.state+' · 修订 '+d.revision,[button('查看与管理',()=>open(d.id),'secondary')]));
      await choices();
    }catch(error){if(valid(e))list.replaceChildren(node('p','error-state',error.message),button('重试',load,'secondary'));}
  }
  let choiceEpoch=0;
  async function choices(){
    const e=++choiceEpoch;const identity=user;if(!identity)return;
    try{const defs=await request('');const sets=await Promise.all(defs.map(async d=>({d,versions:await request(d.id+'/versions')})));if(e!==choiceEpoch||user!==identity)return;
      select.replaceChildren();const seen=new Set();
      for(const {d,versions}of sets)for(const v of versions){const option=new Option(d.name+' · v'+v.version+(d.state!=='ACTIVE'||v.state!=='ACTIVE'?'（不可新装配）':''),v.id);option.selected=state.ids.includes(v.id);select.add(option);seen.add(v.id);}
      for(const id of state.ids)if(!seen.has(id)){const option=new Option('原技能版本（当前不可读取）',id);option.selected=true;select.add(option);}
    }catch(error){if(e===choiceEpoch&&user===identity){select.replaceChildren();for(const id of state.ids){const option=new Option('原技能版本（加载失败）',id);option.selected=true;select.add(option);}notify('技能版本读取失败，请刷新后重试。');}}
  }
  select.onchange=()=>{state.ids=Array.from(select.selectedOptions,o=>o.value);};
  form.onsubmit=guard(async event=>{event.preventDefault();const d=editing;const body={name:name.value.trim(),description:description.value,instructions:instructions.value};
    await cMutation(d?'skills/'+d.id+'/updates':'skills',d?{...body,expected_revision:d.revision}:body,async r=>{form.hidden=true;await open(r.id);await choices();});});
  (window.agentoneHarnessResources??=[]).push((selected,body)=>{if(state.ids.length){if(body.mode!=='configured')throw new Error('Skills需要平台标准Loop');if(state.ids.length>3)throw new Error('最多选择3个技能版本');selected.skill_version_ids=[...state.ids];}});
  const beforeSelection=window.agentoneHarness.selection;
  window.agentoneHarness.selection=function(body){const selected=beforeSelection(body);if(state.ids.length){if(!selected||body.mode!=='configured')throw new Error('Skills需要显式Harness与平台标准Loop');if(state.ids.length>3)throw new Error('最多选择3个技能版本');selected.skill_version_ids=[...state.ids];}return selected;};
  const beforeFill=dFill;dFill=function(d=null){beforeFill(d);state.ids=[...(d?.body?.harness?.skill_version_ids||[])];select.replaceChildren();for(const id of state.ids){const option=new Option('正在读取原技能版本…',id);option.selected=true;select.add(option);}select.disabled=!!d&&d.state!=='ACTIVE';choices();};
  const beforeLoad=cLoad;cLoad=async function(){await beforeLoad();if(user&&ui.page==='library')await load();else if(user&&ui.page==='editor')await choices();};window.agentoneConversation.load=cLoad;
  const beforeReset=cReset;cReset=function(){beforeReset();state.epoch++;choiceEpoch++;state.ids=[];state.selected=null;editing=null;list.replaceChildren();detail.replaceChildren();form.reset();form.hidden=true;select.replaceChildren();};window.agentoneConversation.reset=cReset;
  window.agentoneSkills={load};
})();
