"""BYO model loop. Uses platform mailbox; no provider credentials or network."""
import csv
from decimal import Decimal
import json
import pathlib
import runpy
import sys

context=json.load(sys.stdin)
call=runpy.run_path('/workspace/capability_client.py')['call']
tools=[{'name':'summarize_csv','description':'读取当前Workspace的data.csv，返回amount列的真实合计及行数。','input_schema':{'type':'object','properties':{},'additionalProperties':False}}]
messages=[{'role':m['role'],'content':m['content']['text'] if m['role']=='user' else m['content']} for m in context['history']]
messages.append({'role':'user','content':context['input']['text']})
stats=None;tool_count=0
for model_count in range(1,7):
 response=call('model.call',messages=messages,tools=tools,system=context['snapshot']['system'])
 if not response.get('ok'):raise RuntimeError('Model capability failed: '+response.get('error','UNKNOWN'))
 blocks=response['content'];messages.append({'role':'assistant','content':blocks})
 uses=[b for b in blocks if b['type']=='tool_use']
 if uses:
  results=[]
  for tool in uses:
   tool_count+=1
   if tool_count>8 or tool['name']!='summarize_csv' or tool['input']!={}:raise ValueError('Unsupported tool request')
   rows=list(csv.DictReader(pathlib.Path('data.csv').open(encoding='utf-8')))
   values=[Decimal(row['amount']) for row in rows]
   if not values or not all(v.is_finite() for v in values):raise ValueError('Invalid CSV amount')
   stats={'total':str(sum(values,Decimal(0))),'rows':len(rows)}
   previous=(context.get('checkpoint') or {}).get('last_total')
   if previous is not None:
    stats['previous_total']=str(previous)
    stats['delta']=str(Decimal(stats['total'])-Decimal(previous))
   results.append({'type':'tool_result','tool_use_id':tool['id'],'content':json.dumps(stats)})
  messages.append({'role':'user','content':results});continue
 if response['stop_reason'] not in ('end_turn','stop_sequence'):raise ValueError('Incomplete model reply')
 if stats is None:
  messages.append({'role':'user','content':'必须先调用summarize_csv取得本轮真实数据，再完成回答。'});continue
 answer=''.join(b['text'] for b in blocks if b['type']=='text')
 if not answer.strip():raise ValueError('Empty model reply')
 pathlib.Path('report.md').write_text('# CSV报告\n\n'+answer+'\n',encoding='utf-8')
 print(json.dumps({'protocol':'agentone-conversation-v2','assistant_message':answer,
  'result':{**stats,'model_calls':model_count,'tool_calls':tool_count},'workspace_commit':{'files':['report.md']},
  'checkpoint':{'last_total':stats['total']}},ensure_ascii=False,allow_nan=False))
 break
else:raise RuntimeError('Model loop budget exhausted')
