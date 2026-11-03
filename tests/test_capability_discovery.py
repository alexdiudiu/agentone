import unittest
from unittest.mock import patch
from provider import infra_configuration
from provider.code_adapter import PROFILE
from provider.harness_contract import CAPABILITIES
from provider.managed_contract import IMPLEMENTATIONS
from provider.mcp_remote_bindings import BACKENDS
from provider.mcp_remote_contract import CONNECTION_ID
from provider.mcp_remote_backend import RemoteConnection
from tests import test_browser_intake as fixtures


class CapabilityDiscovery(unittest.TestCase):
    tearDown=fixtures.BrowserIntake.tearDown
    post=fixtures.BrowserIntake.post
    def setUp(self):
        fixtures.BrowserIntake.setUp(self)
        old=infra_configuration.catalog()
        connection=RemoteConnection('https://fixed-private.example/mcp','private-discovery-test-token')
        class Backend:
            implementation_sha256='sha256:'+'a'*64
            def __init__(self):self.connection=connection
        self.backend=Backend()
        for context in [patch.object(infra_configuration,'catalog',return_value=old|{'profiles':old['profiles']+[{'name':'Code','version':'1',**PROFILE}]}),
                        patch.dict(CAPABILITIES,{k:CAPABILITIES[k]|{'state':'implemented'} for k in ['code_execution','mcp_remote']}),
                        patch.dict(IMPLEMENTATIONS,{'code-managed-v1':{'purpose':'code','operations':['execute'],'profile_ref':PROFILE['profile_ref'],'adapter_sha256':'sha256:'+'e'*64}}),
                        patch.dict(BACKENDS,{CONNECTION_ID:self.backend})]:
            context.start();self.addCleanup(context.stop)
        revision=self.infra.get_provider('operator',self.provider['id'])['revision']
        self.infra.provider_action('operator',self.provider['id'],{'action':'verify','expected_revision':revision},'code-config')
        self.code=self.infra.create_template('operator',self.provider['id'],{'name':'Code','version':'1',**PROFILE},'code')
        self.infra.template_action('operator',self.code['id'],{'action':'verify','expected_revision':0},'verify-code')
    def grant(self):
        with self.store.tx() as con:con.executemany("INSERT INTO owner_grants VALUES('developer',?)",[('capability:code',),('capability:mcp_remote',)])
    def get(self,path,actor='developer'):return self.clients[actor].get('/console/v2/api/harness/'+path)

    def test_ordinary_author_discovery_is_scoped_and_contains_no_private_configuration(self):
        self.assertEqual(self.get('managed-templates').json()['code_execution'],[]);self.assertEqual(self.get('remote-connections').json(),[])
        self.grant();code=self.get('managed-templates');remote=self.get('remote-connections')
        self.assertEqual(code.json()['code_execution'][0]['id'],self.code['id'])
        self.assertEqual(remote.json(),[{'connection_id':CONNECTION_ID,'operations':['runtime_info','workspace_rules']}])
        self.assertEqual(self.get('remote-connections','reviewer').json(),[])
        for value in [code.text,remote.text]:
            self.assertNotIn('fixed-private.example',value);self.assertNotIn(self.backend.connection.token,value);self.assertNotIn('image_digest',value);self.assertNotIn('provider_id',value)

    def test_planned_missing_backend_and_missing_implementation_are_not_offered(self):
        self.grant()
        with patch.dict(CAPABILITIES,{'code_execution':CAPABILITIES['code_execution']|{'state':'planned'},'mcp_remote':CAPABILITIES['mcp_remote']|{'state':'planned'}}):
            self.assertEqual(self.get('managed-templates').json()['code_execution'],[]);self.assertEqual(self.get('remote-connections').json(),[])
        with patch.dict(BACKENDS,{},clear=True):self.assertEqual(self.get('remote-connections').json(),[])
        with patch.dict(IMPLEMENTATIONS,{},clear=True):self.assertEqual(self.get('managed-templates').json()['code_execution'],[])

    def test_retired_template_and_unhealthy_provider_disappear(self):
        self.grant()
        with self.store.tx() as con:con.execute("UPDATE infra_providers SET health='UNHEALTHY' WHERE id=?",(self.provider['id'],))
        self.assertEqual(self.get('managed-templates').json()['code_execution'],[])
        with self.store.tx() as con:con.execute("UPDATE infra_providers SET health='HEALTHY' WHERE id=?",(self.provider['id'],))
        self.infra.template_action('operator',self.code['id'],{'action':'retire','expected_revision':1},'retire-code')
        self.assertEqual(self.get('managed-templates').json()['code_execution'],[])

    def test_register_permission_required_even_when_capability_granted(self):
        self.grant()
        with self.store.tx() as con:con.execute("DELETE FROM owner_grants WHERE owner='developer' AND permission='register'")
        self.assertEqual(self.get('managed-templates').status_code,403);self.assertEqual(self.get('remote-connections').status_code,403)
