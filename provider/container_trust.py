"""Operator-only exact-version approvals for shared-kernel BYO execution."""
import json
import os
import re
from pathlib import Path

FIELDS = {'approval_id','owner','version_id','source_sha256','dependency_profile','dependency_sha256'}


def catalog():
    try:
        path = Path(os.environ.get('PROVIDER_CONTAINER_TRUST','/run/container-trust/catalog.json'))
        raw = path.read_bytes()
        if len(raw) > 65536:
            raise ValueError()
        data = json.loads(raw)
        if set(data) != {'version','approvals'} or data['version'] != 1 or not isinstance(data['approvals'], list) or len(data['approvals']) > 32:
            raise ValueError()
        ids = set()
        for entry in data['approvals']:
            if not isinstance(entry,dict) or set(entry) != FIELDS:
                raise ValueError()
            if any(not isinstance(entry[k],str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,80}',entry[k]) for k in ('approval_id','owner','version_id')):
                raise ValueError()
            if entry['approval_id'] in ids or not re.fullmatch(r'[a-f0-9]{64}',entry['source_sha256']):
                raise ValueError()
            ids.add(entry['approval_id'])
            if entry['dependency_profile'] not in ('stdlib-v1','langgraph-v1'):
                raise ValueError()
            digest=entry['dependency_sha256']
            if (entry['dependency_profile']=='stdlib-v1' and digest is not None) or (entry['dependency_profile']!='stdlib-v1' and (not isinstance(digest,str) or not re.fullmatch(r'[a-f0-9]{64}',digest))):
                raise ValueError()
        return data['approvals']
    except (OSError,ValueError,TypeError,KeyError):
        raise ValueError('Container trust catalog unavailable or invalid') from None


def approve(owner, version, dependency):
    wanted={'owner':owner,'version_id':version['id'],'source_sha256':version['sha256'],**dependency}
    wanted={k:wanted[k] for k in FIELDS-{'approval_id'}}
    found=[a for a in catalog() if all(a[k]==v for k,v in wanted.items())]
    if len(found)!=1:
        raise ValueError('Container BYO requires operator approval for this exact version and dependency')
    return found[0]


def require(approval, refs=None, owner=None):
    if not isinstance(approval,dict) or approval not in catalog():
        raise ValueError('Container approval missing or revoked')
    if owner is not None and approval['owner']!=owner:
        raise ValueError('Container approval owner mismatch')
    if refs is not None:
        actual={'version_id':refs.get('version_id'),'source_sha256':refs.get('sha256'),
                'dependency_profile':refs.get('dependency_profile','stdlib-v1'),'dependency_sha256':refs.get('dependency_sha256')}
        if any(approval[k]!=v for k,v in actual.items()):
            raise ValueError('Container approval version or dependency mismatch')
    return approval


def enforce_execution(execution):
    request=json.loads(execution['request_json'])
    if request.get('task_kind')=='byo_agent' and request.get('_plan',{}).get('runtime_kind')=='container':
        from .dependencies import ProvisionAbort
        try:
            require(request.get('_container_approval'),request.get('_agent',{}),execution['user_id'])
        except ValueError:
            raise ProvisionAbort('CONTAINER_TRUST_REVOKED') from None
