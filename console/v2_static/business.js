'use strict';
(() => {
  const card=node('section','capability-card'),check=document.createElement('input');check.type='checkbox';check.id='business-enable';
  const label=node('label','check');label.append(check,document.createTextNode('核对报销金额（只读，不审批或付款）'));
  const policyHint=node('p','small');
  card.append(node('h4','','业务 MCP'),label,node('p','small','管理员配置固定政策与stdio服务；Harness固定政策版本和实现摘要。需业务MCP授权，配置变化后需要重新发布。'),policyHint);$('harness-config').append(card);
  window.addEventListener('agentone:harness-preview',()=>{const b=harnessUI.review?.business_mcp;policyHint.textContent=b?'已核验政策：'+b.policy_id+' · 版本 '+b.policy_version+' · 摘要 '+b.rules_sha256.slice(0,12):'';});
  (window.agentoneHarnessResources??=[]).push(selected=>{if(check.checked){const cap=harnessUI.catalog?.capabilities.mcp_business;if(cap?.state!=='implemented')throw new Error('业务MCP尚未开放');selected.declaration.capabilities.push({capability_id:'mcp_business',implementation_id:cap.implementation_id,operations:['expense_check']});}});
  const beforeFill=dFill;dFill=function(d=null){beforeFill(d);policyHint.replaceChildren();check.checked=!!d?.body?.harness?.declaration.capabilities.find(c=>c.capability_id==='mcp_business');check.disabled=!!d&&d.state!=='ACTIVE';};
  const beforeSelection=window.agentoneHarness.selection;window.agentoneHarness.selection=function(body){const selected=beforeSelection(body);if(check.checked&&!selected)throw new Error('业务MCP需要显式Harness');if(selected&&harnessUI.review?.memory_longterm)selected.memory_namespace_id=harnessUI.review.memory_longterm.namespace_id;return selected;};
  const beforeReset=cReset;cReset=function(){beforeReset();check.checked=false;check.disabled=false;policyHint.replaceChildren();};window.agentoneConversation.reset=cReset;
})();
