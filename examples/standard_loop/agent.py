"""Platform standard loop; executed only by the dedicated guest Runner."""
import csv,json,os,pathlib,runpy,sys
from decimal import Decimal
context=json.load(sys.stdin)
call=runpy.run_path('/workspace/capability_client.py')['call']
contract=runpy.run_path('/workspace/model_protocol_v2.py')
allowed=['summarize_csv','read_file','write_file']
caps=context.get('capabilities',{})
ops=caps.get('memory',{}).get('operations',[])
if 'get' in ops:allowed.append('memory_get')
if 'put' in ops:allowed.append('memory_put')
for operation in caps.get('memory_longterm',{}).get('operations',[]):allowed.append('long_memory_'+operation)
if 'mcp' in caps:allowed.append('runtime_info')
if 'knowledge' in caps:allowed.append('knowledge_search')
if 'mcp_business' in caps:allowed.append('business_expense_check')
browser_ops=caps.get('browser',{}).get('operations',[])
if 'navigate' in browser_ops:allowed.append('browser_navigate')
if 'extract' in browser_ops:allowed.append('browser_extract')
if 'execute' in caps.get('code_execution',{}).get('operations',[]):allowed.append('code_execute')
for remote_op in caps.get('mcp_remote',{}).get('operations',[]):allowed.append('remote_'+remote_op)
if 'harness' in context:allowed=[name for name in allowed if name in context['harness']['allowed_tools']]
tools=[contract['TOOL_CATALOG'][n] for n in allowed]
messages=[{'role':m['role'],'content':m['content']['text'] if m['role']=='user' else m['content']} for m in context['history']]
messages.append({'role':'user','content':context['input']['text']})
written=set();tool_calls=0;tool_events=[];browser_ready=False;code_used=False

def read(name,maximum):
 contract['filename'](name)
 fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW)
 with os.fdopen(fd,'rb') as f:raw=f.read(maximum+1)
 if len(raw)>maximum:raise ValueError('File exceeds tool read limit')
 return raw.decode('utf-8')

def perform(name,args):
 global browser_ready,code_used
 contract['arguments'](name,args)
 if name=='summarize_csv':
  rows=list(csv.DictReader(read('data.csv',12000).splitlines()));values=[Decimal(r['amount']) for r in rows]
  if not values or not all(v.is_finite() for v in values):raise ValueError('CSV requires finite amount values')
  return {'rows':len(rows),'total':str(sum(values,Decimal(0)))}
 if name=='read_file':return {'name':args['name'],'content':read(args['name'],1500)}
 if name=='write_file':
  if args['name']=='data.csv':raise ValueError('Source data is read-only to this tool')
  if args['name'] not in written and len(written)>=4:raise ValueError('Write file count limit')
  fd=os.open(args['name'],os.O_WRONLY|os.O_CREAT|os.O_TRUNC|os.O_NOFOLLOW,0o600)
  with os.fdopen(fd,'w',encoding='utf-8') as f:f.write(args['content'])
  written.add(args['name']);return {'saved':args['name'],'bytes':len(args['content'].encode())}
 if name=='memory_get':return call('get',args['key'])
 if name=='memory_put':return call('put',args['key'],args['value'])
 if name.startswith('long_memory_'):
  operation=name.removeprefix('long_memory_')
  response=call('long_memory.'+operation,args['key'],args.get('value'),**({'expected_revision':args['expected_revision']} if operation!='get' else {}))
  if not response.get('ok'):raise ValueError('Long-term memory operation rejected')
  return response.get('record',response.get('receipt'))
 if name=='business_expense_check':
  response=call('mcp_business.call','expense_check',args)
  if not response.get('ok'):raise ValueError('Business MCP call rejected')
  return response['result']
 if name=='knowledge_search':
  response=call('knowledge.search',args['query'])
  if not response.get('ok'):raise ValueError('Knowledge search rejected')
  return response['result']
 if name=='runtime_info':return call('mcp.call','runtime_info',args)
 if name in ('remote_runtime_info','remote_workspace_rules'):
  response=call('mcp_remote.call',name.removeprefix('remote_'),args)
  if not response.get('ok'):raise ValueError('Remote MCP tool failed')
  return response['result']
 if name=='code_execute':
  if code_used:raise ValueError('Code environment permits one execution only')
  code_used=True
  allocated=call('code.acquire')
  if not allocated.get('ok'):raise ValueError('Code allocation failed')
  response=call('code.execute',args['source'])
  if not response.get('ok'):raise ValueError('Code execution unresolved')
  value=response['result']
  if value.get('status')!='completed' or value.get('exit_code')!=0:raise ValueError('Code execution failed or timed out')
  summary={'text':value.get('text',''),'truncated':value.get('truncated') is True,'exit_code':0}
  while len(json.dumps(summary,ensure_ascii=False,separators=(',',':')).encode())>1900:
   summary['text']=summary['text'][:len(summary['text'])//2];summary['truncated']=True
  return summary
 if name in ('browser_navigate','browser_extract'):

  if not browser_ready:
   allocated=call('browser.acquire')
   if not allocated.get('ok'):raise ValueError('Browser allocation failed')
   browser_ready=True
  response=call('browser.navigate',args['url']) if name=='browser_navigate' else call('browser.extract')
  if not response.get('ok'):raise ValueError('Browser tool failed')
  value=response['result']
  if name=='browser_navigate':return {'navigated':value.get('navigated') is True}
  def clip(text,maximum):return text.encode('utf-8')[:maximum].decode('utf-8',errors='ignore')
  summary={'title':clip(value.get('title',''),128),'url':clip(value.get('url',''),512),'text':clip(value.get('text',''),1024),
           'http_status':value.get('status') if type(value.get('status')) is int and 100<=value['status']<=599 else None,
           'truncated':False}
  while len(json.dumps(summary,ensure_ascii=False,separators=(',',':')).encode())>1900:
   for field in ('text','title','url'):
    if summary[field]:summary[field]=summary[field][:len(summary[field])//2];break
   else:raise ValueError('Browser summary metadata exceeds limit')
  summary['truncated']=any(summary[key]!=value.get(key,'') for key in ('title','url','text'))
  return summary
 raise ValueError('Unsupported tool')

for model_calls in range(1,7):
 response=call('model.call',messages=messages,tools=tools,system=context['snapshot']['system'])
 if not response.get('ok'):raise RuntimeError('Model capability failed: '+response.get('error','UNKNOWN'))
 blocks=response['content'];messages.append({'role':'assistant','content':blocks});uses=[b for b in blocks if b['type']=='tool_use']
 if uses:
  results=[]
  for use in uses:
   tool_calls+=1
   if tool_calls>8 or use['name'] not in allowed:raise RuntimeError('Tool budget or catalog exceeded')
   try:
    value=perform(use['name'],use['input']);raw=json.dumps(value,ensure_ascii=False,allow_nan=False,separators=(',',':'))
    if len(raw.encode())>2048:raise ValueError('Tool response too large')
    result={'type':'tool_result','tool_use_id':use['id'],'content':raw}
   except (ValueError,OSError,KeyError,ArithmeticError):result={'type':'tool_result','tool_use_id':use['id'],'content':'Tool failed: input, file or quota invalid','is_error':True}
   tool_events.append({'name':use['name'],'status':'FAILED' if result.get('is_error') else 'OK'})
   results.append(result)
  messages.append({'role':'user','content':results});continue
 if response['stop_reason'] not in ('end_turn','stop_sequence'):raise RuntimeError('Incomplete model reply')
 answer=''.join(b['text'] for b in blocks if b['type']=='text')
 if not answer.strip():raise RuntimeError('Empty model reply')
 print(json.dumps({'protocol':'agentone-conversation-v2','assistant_message':answer,'result':{'model_calls':model_calls,'tool_calls':tool_calls,'tool_events':tool_events},'workspace_commit':{'files':sorted(written)}},ensure_ascii=False,allow_nan=False));break
else:raise RuntimeError('Standard loop budget exhausted')
