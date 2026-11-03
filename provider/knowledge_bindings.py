from .knowledge import Knowledge,ledger
from .db import Conflict


def freeze(con,owner,compiled,ids):
    selected=next((x for x in compiled['manifest']['capabilities'] if x['capability_id']=='knowledge'),None)
    if not selected:
        if ids:raise ValueError('Knowledge versions require explicit search capability')
        return None
    from .capability_services import require_enabled
    require_enabled(con,'knowledge')
    ledger().read()
    if not ids:raise ValueError('Select knowledge document versions')
    return {'versions':Knowledge.freeze(con,owner,ids),'operations':['search'],'retrieval':'lexical-v1'}


def validate(con,owner,bundle,*,runtime=True):
    selected=next((x for x in bundle['manifest']['capabilities'] if x['capability_id']=='knowledge'),None)
    binding=bundle.get('knowledge')
    if bool(selected)!=bool(binding):raise Conflict('Knowledge declaration mismatch')
    if binding and runtime:
        from .harness_contract import CAPABILITIES
        from .capability_services import require_enabled
        if CAPABILITIES['knowledge']['state']!='implemented':raise Conflict('Knowledge execution unavailable')
        require_enabled(con,'knowledge');ledger().read()
        for ref in binding['versions']:
            row=Knowledge.version(con,owner,ref['id'])
            if any(row[k]!=ref[k] for k in ref):raise Conflict('Pinned knowledge version changed')
    return binding
