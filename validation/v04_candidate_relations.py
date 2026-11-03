"""No execution: project actual V4-2C records using a read-only mounted database."""
import hashlib,json,sqlite3
from pathlib import Path
from types import SimpleNamespace
from provider.runtime_relations import RuntimeRelations
path=Path('/data/provider.sqlite3')
def digest():
    with sqlite3.connect('file:'+str(path)+'?mode=ro',uri=True) as con:return hashlib.sha256('\n'.join(con.iterdump()).encode()).hexdigest()
before=digest();projection=RuntimeRelations(SimpleNamespace(path=path))
with sqlite3.connect('file:'+str(path)+'?mode=ro',uri=True) as con:
    con.row_factory=sqlite3.Row
    turns=con.execute('SELECT id,owner,conversation_id FROM conversation_turns ORDER BY created_at').fetchall()
    services=con.execute('SELECT id,owner FROM deployments ORDER BY id').fetchall()
views=[projection.turn(t['owner'],t['conversation_id'],t['id']) for t in turns]
assert len(views)==9
assert all(v['cleanup']['state']=='RELEASED' and v['cleanup']['unreleased']=={'main':0,'children':0} for v in views)
assert all(v['main'][0]['runtime_kind']=='vm' and v['main'][0]['provider_id'] and v['main'][0]['template_id'] for v in views)
assert all(v['deployment_origin'] for v in views)
assert sum(v['execution']['state']=='FAILED' for v in views)==2
assert sum(v['execution']['state']=='CANCELED' for v in views)==1
assert {v['execution']['error_code'] for v in views if v['execution']['has_error']}=={'USER_CANCELED','JOB_EXIT_NONZERO','WORKER_RESTARTED'}
related=[projection.deployment_conversations(s['owner'],s['id']) for s in services]
assert sum(len(x['items']) for x in related)==4
assert before==digest()
print(json.dumps({'passed':True,'scope':'read-only projection over previous real VM/model candidate records; no new execution','turns':len(views),'main_lease_records':sum(len(v['main']) for v in views),'child_lease_records':sum(len(v['children']) for v in views),'call_summaries':sum(v['call_count'] for v in views),'all_cleanup_released':True,'fault_codes_distinguished':True,'all_main_templates_identified':True,'all_deployment_origins_present':True,'associated_conversations':sum(len(x['items']) for x in related),'database_unchanged':True,'database_logical_sha256':before}))
