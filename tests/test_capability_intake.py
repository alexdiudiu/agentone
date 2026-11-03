import copy
import unittest
from unittest.mock import patch
from provider.harness_contract import catalog
from provider.mcp_remote_bindings import BACKENDS
from tests import test_capability_discovery as fixtures

class CapabilityIntake(unittest.TestCase):
    tearDown=fixtures.CapabilityDiscovery.tearDown
    post=fixtures.CapabilityDiscovery.post
    grant=fixtures.CapabilityDiscovery.grant
    def setUp(self):
        fixtures.CapabilityDiscovery.setUp(self);self.grant()
        caps=self.body['harness']['declaration']['capabilities']
        caps[:]=[c for c in caps if c['capability_id']!='browser']
        caps.extend([{'capability_id':kind,'implementation_id':catalog()['capabilities'][kind]['implementation_id'],'operations':ops} for kind,ops in [('code_execution',['execute']),('mcp_remote',['runtime_info'])]])
        self.body['harness'].pop('browser_policy');self.body['harness']['managed_templates']={'code_execution':self.code['id']};self.body['harness']['declaration']['catalog_sha256']=catalog()['catalog_sha256']
    def preview(self,body=None,headers=None):return self.clients['developer'].post('/console/v2/api/harness/preview-binding',json=body or self.body['harness'],headers=headers or self.headers['developer'])

    def test_precheck_save_readback_publish_freezes_code_and_remote_and_allocates_nothing(self):
        result=self.preview();self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json()['managed']['budget'],{'cpu':2,'memory_mb':1280,'max_children':1})
        self.assertEqual(result.json()['remote_mcp']['operations'],['runtime_info'])
        draft=self.post('drafts',self.body,'component-draft')
        read=self.clients['developer'].get('/console/v2/api/conversation/drafts/'+draft['id']).json()
        self.assertEqual(read['body']['harness'],self.body['harness'])
        release=self.post('drafts/'+draft['id']+'/releases',{'expected_revision':0,'purpose':'publish'},'component-release')
        self.assertEqual(release['publication']['harness']['managed']['bindings']['code_execution']['template_id'],self.code['id'])
        self.assertEqual(release['publication']['harness']['remote_mcp']['operations'],['runtime_info'])
        for table in ['infra_executions','runtime_leases','capability_resource_leases','external_calls']:self.assertFalse(self.store.query('SELECT * FROM '+table))

    def test_csrf_identity_injection_and_remote_endpoint_forgery_rejected(self):
        self.assertEqual(self.preview(headers={'Origin':'https://console.test'}).status_code,403)
        for field in ['owner','token','remote_url','remote_connection_id']:
            bad=copy.deepcopy(self.body['harness']);bad[field]='forged'
            self.assertEqual(self.preview(bad).status_code,422)

    def test_connection_disappears_or_permission_revoked_before_publish_fails_closed(self):
        self.assertEqual(self.preview().status_code,200)
        draft=self.post('drafts',self.body,'stale-component')
        with patch.dict(BACKENDS,{},clear=True):self.post('drafts/'+draft['id']+'/releases',{'expected_revision':0,'purpose':'publish'},'no-connection',expect=409)
        with self.store.tx() as con:con.execute("DELETE FROM owner_grants WHERE owner='developer' AND permission='capability:code'")
        self.post('drafts/'+draft['id']+'/releases',{'expected_revision':0,'purpose':'publish'},'no-code',expect=403)
        self.assertFalse(self.store.query('SELECT * FROM publication_harness'))

    def test_new_draft_operations_do_not_change_existing_publication(self):
        first=self.post('drafts',self.body,'first-component')
        publication=self.post('drafts/'+first['id']+'/releases',{'expected_revision':0,'purpose':'publish'},'first-release')['publication']
        second=copy.deepcopy(self.body)
        for cap in second['harness']['declaration']['capabilities']:
            if cap['capability_id']=='mcp_remote':cap['operations']=['workspace_rules']
        new=self.post('drafts',second,'second-component')
        changed=self.post('drafts/'+new['id']+'/releases',{'expected_revision':0,'purpose':'publish'},'second-release')['publication']
        self.assertEqual(changed['harness']['remote_mcp']['operations'],['workspace_rules'])
        original=self.clients['developer'].get('/console/v2/api/conversation/publications/'+publication['id']).json()
        self.assertEqual(original['harness']['remote_mcp']['operations'],['runtime_info'])
