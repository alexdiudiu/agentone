# Same pinned LangGraph framework as A2; this variant uses a real bound model.
import json,pathlib,runpy,sys,time,importlib.metadata
from typing import TypedDict
from langgraph.graph import StateGraph,START,END

context=json.load(sys.stdin);params=context['input'];call=runpy.run_path('/workspace/capability_client.py')['call']
trace=[];mode=params.get('mode','normal')
if mode=='mcp_probe':
 listing=call('mcp.list');first=call('mcp.call','runtime_info',{'kind':'vm'});blocked=call('mcp.call','workspace_rules',{})
 if params.get('hold'):time.sleep(6)
 second=call('mcp.call','runtime_info',{'kind':'microvm'})
 print(json.dumps({'protocol':'agentone-python-v1','result':{'listing':listing,'first':first,'blocked':blocked,'second':second}}));raise SystemExit(0)
if mode=='model_probe':
 first=call('model.call',messages=[{'role':'user','content':params.get('prompt','Reply only OK.')}],tools=[])
 if params.get('hold'):time.sleep(6)
 second=call('model.call',messages=[{'role':'user','content':'Reply only OK.'}],tools=[])
 print(json.dumps({'protocol':'agentone-python-v1','result':{'first':first,'second':second}}));raise SystemExit(0)
work=pathlib.Path(context['workspace']['path']);state_path=work/'combined.json'
previous=json.loads(state_path.read_text()) if state_path.exists() else {'runs':0}
remembered=call('get','combined');assert remembered['ok'],remembered
listing=call('mcp.list');assert listing['ok'],listing
kind=params.get('kind','vm')
tools=[{'name':'runtime_info','description':'Read real configured runtime specifications.','input_schema':{'type':'object','properties':{'kind':{'type':'string','enum':['vm','microvm','container']}},'required':['kind'],'additionalProperties':False}}]
class State(TypedDict):
 messages:list
 response:dict
 rounds:int

def model(state):
 response=call('model.call',messages=state['messages'],tools=tools,system='You are a sandbox validation agent. First use runtime_info exactly once to obtain facts, then briefly answer using its result. Do not invent tool output.')
 assert response['ok'],response
 trace.append({'node':'model','model':response['model'],'usage':response['usage'],'real_model_call':response['real_model_call']})
 return {'messages':state['messages']+[{'role':'assistant','content':response['content']}],'response':response,'rounds':state.get('rounds',0)+1}

def tool(state):
 results=[]
 for block in state['response']['content']:
  if block['type']=='tool_use':
   assert block['name']=='runtime_info'
   reply=call('mcp.call',block['name'],block['input']);assert reply['ok'],reply
   trace.append({'node':'tool','name':block['name'],'arguments':block['input'],'result':reply['result'],'protocol_version':reply['protocol_version'],'sdk_version':reply['sdk_version']})
   results.append({'type':'tool_result','tool_use_id':block['id'],'content':json.dumps(reply['result'])})
 return {'messages':state['messages']+[{'role':'user','content':results}]}

def route(state):
 if any(b['type']=='tool_use' for b in state['response']['content']):
  assert state['rounds']<3
  return 'tool'
 return END

builder=StateGraph(State);builder.add_node('model',model);builder.add_node('tool',tool);builder.add_edge(START,'model');builder.add_conditional_edges('model',route,['tool',END]);builder.add_edge('tool','model')
result=builder.compile().invoke({'messages':[{'role':'user','content':f'Use runtime_info with kind={kind}. Then briefly state its memory_mb and network setting.'}],'rounds':0},{'recursion_limit':8})
assert any(x['node']=='tool' for x in trace)
runs=previous['runs']+1
saved=call('put','combined',{'runs':runs,'last_kind':kind});assert saved['ok'],saved
state_path.write_text(json.dumps({'runs':runs,'last_kind':kind}))
print(json.dumps({'protocol':'agentone-python-v1','result':{'framework':'langgraph','framework_version':importlib.metadata.version('langgraph'),'model_mode':'real_model','real_model_call':True,'session_id':context.get('session_id'),'previous_workspace_runs':previous['runs'],'previous_memory':remembered['value'],'runs':runs,'trace':trace,'final_content':result['response']['content']},'workspace_commit':{'files':['combined.json']}}))
