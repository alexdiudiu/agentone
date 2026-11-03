"""Host-derived Agent scope, immutable publication and revocable conversation binding."""
import hashlib
import json
from pathlib import Path
from .agent_domain import AgentDomain, packed
from .db import Conflict
from .long_memory import LongMemory
from .products import require

KIND='memory_longterm'
PERMISSIONS={'get':'memory:read','put':'memory:write','delete':'memory:write'}


def implementation_sha256():
    files=('long_memory.py','long_memory_bindings.py','long_memory_calls.py','memory_forget.py')
    return 'sha256:'+hashlib.sha256(b''.join(Path(__file__).with_name(n).read_bytes() for n in files)).hexdigest()


def freeze(con,owner,compiled,agent_id):
    selected=next((x for x in compiled['manifest']['capabilities'] if x['capability_id']==KIND),None)
    if not selected:return None
    from .capability_services import require_enabled
    require_enabled(con,KIND)
    for op in selected['operations']:require(con,owner,PERMISSIONS[op])
    if agent_id is None:raise ValueError('Prepare the Agent before resolving long-term Memory binding')
    LongMemory.agent(con,owner,agent_id,writable=True)
    ns=con.execute('SELECT id FROM long_memory_namespaces WHERE owner=? AND agent_id=?',(owner,agent_id)).fetchone()
    if ns is None:raise Conflict('Create the Agent long-term Memory namespace before publication')
    return {'agent_id':agent_id,'namespace_id':ns['id'],'operations':selected['operations'],'implementation_sha256':implementation_sha256()}


def validate(con,owner,bundle,*,runtime=True):
    selected=next((x for x in bundle['manifest']['capabilities'] if x['capability_id']==KIND),None)
    binding=bundle.get(KIND)
    if bool(selected)!=bool(binding):raise Conflict('Long-term Memory declaration mismatch')
    if not binding:return None
    ns=con.execute('SELECT owner,agent_id FROM long_memory_namespaces WHERE id=?',(binding['namespace_id'],)).fetchone()
    if not ns or (ns['owner'],ns['agent_id'])!=(owner,binding['agent_id']) or binding['operations']!=selected['operations']:
        raise Conflict('Long-term Memory scope mismatch')
    if runtime:
        from .harness_contract import CAPABILITIES
        if CAPABILITIES[KIND]['state']!='implemented':raise Conflict('Long-term Memory execution is not enabled')
        if freeze(con,owner,bundle,binding['agent_id'])!=binding:raise Conflict('Pinned long-term Memory implementation changed')
    return binding


def bind_conversation(con,revision,binding):
    if binding:
        raw=packed(binding)
        con.execute("INSERT INTO external_bindings VALUES(?, 'memory_longterm', ?, ?, 'ACTIVE')",(revision,raw,hashlib.sha256(raw.encode()).hexdigest()))


def execution_binding(con,execution,bundle):
    binding=validate(con,execution['user_id'],bundle) if bundle else None
    if not binding:raise Conflict('Long-term Memory is not declared')
    request=json.loads(execution['request_json']);marker=request.get('_conversation',{});refs=request.get('_agent',{})
    conv=AgentDomain.owned(con,'conversations',marker.get('conversation_id'),execution['user_id'])
    turn=AgentDomain.owned(con,'conversation_turns',marker.get('turn_id'),execution['user_id'])
    if turn['execution_id']!=execution['id'] or turn['conversation_id']!=conv['id'] or turn['state']!='ACTIVE':raise Conflict('Long-term Memory turn mismatch')
    pub=AgentDomain.owned(con,'conversation_publications',conv['publication_id'],execution['user_id'])
    if conv['state']!='ACTIVE' or pub['product_id']!=binding['agent_id']:raise Conflict('Long-term Memory conversation or Agent mismatch')
    row=con.execute("SELECT * FROM external_bindings WHERE revision_id=? AND kind='memory_longterm'",(conv['revision_id'],)).fetchone()
    expected=binding|{'policy_sha256':hashlib.sha256(packed(binding).encode()).hexdigest()}
    if not row or row['state']!='ACTIVE' or json.loads(row['policy_json'])!=binding or row['policy_sha256']!=expected['policy_sha256'] or refs.get('memory_longterm_binding')!=expected:
        raise Conflict('Long-term Memory execution binding changed or revoked')
    return binding,conv
