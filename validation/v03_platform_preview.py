"""Local UI fixture only: real APIs/DB, simulated infrastructure probe, no sandboxes."""
import hashlib
import io
import json
import os
import tempfile
from pathlib import Path
from urllib.error import HTTPError

import uvicorn
from fastapi.testclient import TestClient

root = Path(tempfile.mkdtemp(prefix='agentone-v03-preview-'))
os.environ['PROVIDER_DATA'] = str(root / 'provider')
from provider import api
from provider.infra_configuration import LocalProbe
from console.accounts import Accounts
from console.v2_app import create_app
from console.v2_client import OwnerClient

# Explicit test fixture: these results do not prove real Provider health.
LocalProbe.__call__ = lambda self, kinds: {kind: {'ok': True, 'managed_instances': 0} for kind in kinds}
records = {name: {'role': 'user', 'token': hashlib.sha256(('preview-only-' + name).encode()).hexdigest(),
                 'grants': ['register', 'publish', 'invoke', 'workspace_write', 'model:deepseek-anthropic-v1'] + (['platform:manage'] if name == 'operator' else [])}
           for name in ['operator', 'developer']}
if os.environ.get('AGENTONE_PREVIEW_BROWSER')=='1':
    from provider import infra_configuration as configuration
    from provider.browser_published import PROFILE,IMPLEMENTATION
    from provider.harness_contract import CAPABILITIES
    from provider.managed_contract import IMPLEMENTATIONS
    original=configuration.catalog()
    configuration.catalog=lambda:original|{'profiles':original['profiles']+[{'name':'browser-ui-fixture','version':'1',**PROFILE}]}
    CAPABILITIES['browser']=CAPABILITIES['browser']|{'state':'implemented','implementation_id':IMPLEMENTATION}
    IMPLEMENTATIONS[IMPLEMENTATION]={'purpose':'browser','operations':['navigate','extract'],'policy_contract':'https-hosts-v1','profile_ref':PROFILE['profile_ref'],'adapter_sha256':'sha256:'+'e'*64}
    for record in records.values():record['grants'].append('capability:browser')
if os.environ.get('AGENTONE_PREVIEW_CAPABILITIES')=='1':
    from provider import infra_configuration as configuration
    from provider.code_adapter import PROFILE as CODE_PROFILE
    from provider.harness_contract import CAPABILITIES
    from provider.managed_contract import IMPLEMENTATIONS
    from provider.mcp_remote_bindings import BACKENDS
    from provider.mcp_remote_backend import RemoteConnection
    from provider.mcp_remote_contract import CONNECTION_ID
    capability_catalog=configuration.catalog()
    configuration.catalog=lambda:capability_catalog|{'profiles':capability_catalog['profiles']+[{'name':'code-ui-fixture','version':'1',**CODE_PROFILE}]}
    CAPABILITIES['code_execution']=CAPABILITIES['code_execution']|{'state':'implemented'}
    CAPABILITIES['mcp_remote']=CAPABILITIES['mcp_remote']|{'state':'implemented'}
    IMPLEMENTATIONS['code-managed-v1']={'purpose':'code','operations':['execute'],'profile_ref':CODE_PROFILE['profile_ref'],'adapter_sha256':'sha256:'+'e'*64}
    class UIOnlyRemote:
        implementation_sha256='sha256:'+'e'*64
        connection=RemoteConnection('https://fixture.invalid/mcp','ui-only-placeholder-token')
        def __call__(self,*args):raise RuntimeError('UI fixture never dispatches tools')
    BACKENDS[CONNECTION_ID]=UIOnlyRemote()
    for record in records.values():record['grants'].extend(['capability:code','capability:mcp_remote'])
if os.environ.get('AGENTONE_PREVIEW_FULL')=='1':
    from provider.harness_contract import CAPABILITIES
    from provider.memory_forget import ForgetLedger
    ledger=ForgetLedger.initialize(root/'independent-ledger');os.environ['PROVIDER_MEMORY_LEDGER']=str(ledger.path)
    CAPABILITIES['memory_longterm']=CAPABILITIES['memory_longterm']|{'state':'implemented'}
    from provider.capability_services import CapabilityServices
    CapabilityServices.verify=lambda self,kind:None
if os.environ.get('AGENTONE_PREVIEW_MEMORY')=='1':
    for record in records.values():record['grants'].extend(['memory:read','memory:write'])
api.store.init()
api.store.seed_users(records)
fixture_monitor = None
# Opt-in local Harness UI fixture. It seeds only temporary registry metadata.
if os.environ.get('AGENTONE_PREVIEW_HARNESS') == '1':
    from provider.infra_control import InfraControl
    from provider.infra_configuration import catalog
    infra = InfraControl(api.store)
    provider = infra.create_provider('operator', {'name': 'UI fixture main environment', 'adapter': 'local-sandbox-v1',
        'config_ref': 'local-lab', 'runtime_kinds': ['container','microvm','vm']}, 'fixture-provider')
    infra.provider_action('operator',provider['id'],{'action':'verify','expected_revision':0},'fixture-verify')
    for profile in catalog()['profiles']:
        template = infra.create_template('operator',provider['id'],profile,'fixture-'+profile['profile_ref'])
        infra.template_action('operator',template['id'],{'action':'verify','expected_revision':0},'fixture-verify-'+template['id'])
    infra.provider_action('operator',provider['id'],{'action':'enable','expected_revision':1},'fixture-enable')
    from provider.health_monitor import HealthMonitor
    fixture_monitor = HealthMonitor(api.store)
    fixture_monitor.start()
if os.environ.get('AGENTONE_PREVIEW_MEMORY')=='1':
    import base64
    from provider.conversations import Conversations
    from provider.long_memory import LongMemory
    source=b'print("UI fixture: never executed")'
    agent=Conversations(api.store).register('developer',{'name':'长期记忆体验 Agent','source_b64':base64.b64encode(source).decode(),'sha256':hashlib.sha256(source).hexdigest(),'dependency_profile':'stdlib-v1','input_mode':'text','prompt_mode':'external'},'fixture-memory-agent')
    memory=LongMemory(api.store);memory.create('developer',agent['id'],'fixture-memory-namespace')
    memory.put('developer',agent['id'],'report_style',{'format':'简洁中文','include_sources':True},0,'fixture-memory-value')
upstream = TestClient(api.app)


def transport(path, method, payload, headers):
    r = upstream.request(method, path, json=payload, headers=headers)
    if r.status_code >= 400:
        raise HTTPError('http://fixture.invalid', r.status_code, 'fixture upstream error', {}, io.BytesIO(r.content))
    return r.json()


credentials = root / 'users.json'
credentials.write_text(json.dumps(records))
accounts = Accounts(root / 'identity')
for name in records:
    accounts.create(name, 'v03-local-preview-password', name, 'admin' if name == 'operator' else 'developer')
port=int(os.environ.get('AGENTONE_PREVIEW_PORT','18233'))
app = create_app(accounts, ('http://127.0.0.1:'+str(port),), secure_cookie=False, client=OwnerClient(credentials, transport))
if __name__ == '__main__':
    try:
        uvicorn.run(app, host='127.0.0.1', port=port, log_level='warning', access_log=False)
    finally:
        if fixture_monitor:
            fixture_monitor.stop()
