"""Read-only local envelope sizing. Does not start a guest or call a model."""
import json, tracemalloc
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
limits = json.loads((ROOT / 'docs/v0.2/contracts/budgets.json').read_text())
def encoded(obj):
    return json.dumps(obj,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode()
# Near-limit multibyte history, a full tool catalog and every allowed tool observation.
history = [{'role': 'user' if n%2==0 else 'assistant', 'content': '分析'*200} for n in range(24)]
assert len(encoded(history)) <= limits['history_bytes']
messages = history + [{'role':'user','content':'比较'*600}]
for n in range(limits['tool_calls_per_turn']):
    messages.append({'role':'tool','call_id':str(n),'content':'x'*limits['tool_result_bytes']})
request = {'system':'s'*limits['system_text_bytes'],'messages':messages,'tools':[{'name':f'tool_{n}','schema':{'type':'object'}} for n in range(6)]}
context = {'protocol':limits['protocol'],'conversation_id':'conv-example','turn_id':'turn-example','publication_id':'pub-example','system':request['system'],'history':history,'input':{'text':'比较'*600},'attachments':[{'name':'data.csv','version':1}],'checkpoint':{'summary':'x'*(limits['checkpoint_bytes']-100)}}
tracemalloc.start()
for _ in range(100):
    r=encoded(request); c=encoded(context);json.loads(r);json.loads(c)
_,peak=tracemalloc.get_traced_memory();tracemalloc.stop()
assert len(r)<=limits['model_request_bytes'] and len(c)<=limits['guest_context_bytes']
# Boundaries are byte-based, not character-count based; no overflow is silently trimmed.
assert len(('数'*1365).encode()) <= limits['user_message_bytes']
assert len(('数'*1366).encode()) > limits['user_message_bytes']
report={'passed':True,'scope':'Local compact JSON envelope serialization; no guest/model/runtime-memory proof','history_messages':len(history),'history_bytes':len(encoded(history)),'model_request_bytes':len(r),'model_limit_bytes':limits['model_request_bytes'],'guest_context_bytes':len(c),'guest_limit_bytes':limits['guest_context_bytes'],'probe_iterations':100,'serialization_peak_allocated_bytes':peak,'unicode_byte_boundary_checked':True,'provider_source_changed':False}
(ROOT/'evidence/v02/budget-probe.json').write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps(report,indent=2))
