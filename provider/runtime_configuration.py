"""Host-only explicit activation, identical for API and Worker; no automatic user grants."""
import json
import os
import subprocess
from pathlib import Path
from .db import Conflict


def configure(store):
    path=os.environ.get('PROVIDER_RUNTIME_CONFIGURATION')
    if not path:return {'managed_adapters':{},'capability_adapters':{}}
    source=Path(path)
    if source.is_symlink() or source.stat().st_size>16384:raise ValueError('Invalid host runtime configuration')
    config=json.loads(source.read_text())
    if type(config) is not dict or set(config)-{'version','enabled','remote','business'} or config.get('version')!=1 or type(config.get('enabled')) is not list:
        raise ValueError('Invalid host runtime configuration fields')
    enabled=config['enabled']
    if any(type(k) is not str or k not in ('browser','code_execution','mcp_remote','memory_longterm','knowledge','mcp_business') for k in enabled) or len(set(enabled))!=len(enabled):raise ValueError('Invalid enabled capability')
    from .harness_contract import CAPABILITIES
    from .managed_contract import IMPLEMENTATIONS
    from . import infra_configuration
    managed={};reapers={};profiles=[]
    if 'mcp_business' in enabled:
        from . import business_backend
        business_backend.BACKEND=business_backend.BusinessBackend(config.get('business'))
        proof=subprocess.run(['/opt/mcp-venv/bin/python','-I','-c','import importlib.metadata;print(importlib.metadata.version("mcp"))'],capture_output=True,text=True,timeout=5,check=True)
        if proof.stdout.strip()!='2.3.0':raise ValueError('Pinned business MCP SDK unavailable')
    elif 'business' in config:raise ValueError('Disabled business service must not be configured')
    if 'knowledge' in enabled:
        from .knowledge import ledger
        ledger().read()
    if 'memory_longterm' in enabled:
        from .memory_forget import ForgetLedger
        ledger=ForgetLedger.configured()
        if ledger is None:raise Conflict('Long-term execution requires independent deletion ledger')
        # Availability is checked by the service probe and every memory access.
        # A damaged ledger must not block startup of resource reclamation.
    if 'browser' in enabled:
        from .browser_adapter import IMAGE,security_options
        from .browser_published import PublishedBrowser,PROFILE,IMPLEMENTATION
        adapter=PublishedBrowser(store.root);adapter.client.images.get(IMAGE);security_options()
        managed[(IMPLEMENTATION,'container')]=adapter;reapers[('container','browser')]=adapter
        profiles.append({'name':'managed-browser','version':'1',**PROFILE})
        IMPLEMENTATIONS[IMPLEMENTATION]={'purpose':'browser','operations':['navigate','extract'],'adapter_sha256':adapter.implementation_sha256,'policy_contract':'https-hosts-v1','profile_ref':PROFILE['profile_ref']}
        CAPABILITIES['browser']=CAPABILITIES['browser']|{'implementation_id':IMPLEMENTATION}
    if 'code_execution' in enabled:
        from .code_adapter import CodeAdapter,PROFILE
        from .adapter import IMAGE
        adapter=CodeAdapter(store.root);adapter.client.images.get(IMAGE)
        managed[('code-managed-v1','container')]=adapter;reapers[('container','code')]=adapter
        profiles.append({'name':'managed-code','version':'1',**PROFILE})
        IMPLEMENTATIONS['code-managed-v1']={'purpose':'code','operations':['execute'],'adapter_sha256':adapter.implementation_sha256,'profile_ref':PROFILE['profile_ref']}
    if 'mcp_remote' in enabled:
        from .mcp_remote_backend import RemoteConnection,RemoteMCPBackend
        from .mcp_remote_bindings import BACKENDS
        from .mcp_remote_contract import CONNECTION_ID
        remote=config.get('remote')
        if type(remote) is not dict or set(remote)!={'url','token','ca_pem'}:raise ValueError('Fixed remote connection required')
        backend=RemoteMCPBackend(RemoteConnection(**remote))
        # Remote outage must not prevent Worker startup and orphan recovery.
        proof=subprocess.run([backend.python,'-I','-c','import importlib.metadata;print(importlib.metadata.version("mcp"))'],capture_output=True,text=True,timeout=5,check=True)
        if proof.stdout.strip()!='2.3.0':raise ValueError('Pinned MCP SDK unavailable')
        BACKENDS[CONNECTION_ID]=backend
    elif 'remote' in config:raise ValueError('Disabled remote connection must not be configured')
    infra_configuration.EXTRA_PROFILES[:]=profiles
    for name in enabled:CAPABILITIES[name]=CAPABILITIES[name]|{'state':'implemented'}
    return {'managed_adapters':managed,'capability_adapters':reapers}
