import copy
import unittest
from unittest.mock import patch

from provider.browser_published import PROFILE,IMPLEMENTATION
from provider.harness_contract import CAPABILITIES,catalog
from provider.managed_contract import IMPLEMENTATIONS
from provider import infra_configuration
from tests import test_harness_bff as fixtures


class BrowserIntake(unittest.TestCase):
    tearDown=fixtures.HarnessBFFTests.tearDown
    post=fixtures.HarnessBFFTests.post

    def setUp(self):
        fixtures.HarnessBFFTests.setUp(self)
        old=infra_configuration.catalog()
        for context in [patch.object(infra_configuration,'catalog',return_value=old|{'profiles':old['profiles']+[{'name':'Browser','version':'1',**PROFILE}]}),
                        patch.dict(CAPABILITIES,{'browser':CAPABILITIES['browser']|{'state':'implemented','implementation_id':IMPLEMENTATION}}),
                        patch.dict(IMPLEMENTATIONS,{IMPLEMENTATION:{'purpose':'browser','operations':['navigate','extract'],'adapter_sha256':'sha256:'+'e'*64,'policy_contract':'https-hosts-v1','profile_ref':PROFILE['profile_ref']}})]:
            context.start();self.addCleanup(context.stop)
        with self.store.tx() as con:con.execute('UPDATE infra_providers SET runtime_kinds_json=? WHERE id=?',('["vm","container"]',self.provider['id']))
        revision=self.infra.get_provider('operator',self.provider['id'])['revision']
        self.infra.provider_action('operator',self.provider['id'],{'action':'verify','expected_revision':revision},'refresh-config')
        self.browser=self.infra.create_template('operator',self.provider['id'],{'name':'Browser','version':'1',**PROFILE},'browser')
        self.infra.template_action('operator',self.browser['id'],{'action':'verify','expected_revision':0},'verify-browser')
        with self.store.tx() as con:con.execute("INSERT INTO owner_grants VALUES('developer','capability:browser')")
        self.body['harness']['declaration']['catalog_sha256']=catalog()['catalog_sha256']
        self.body['harness']['declaration']['capabilities'].append({'capability_id':'browser','implementation_id':IMPLEMENTATION,'operations':['navigate','extract']})
        self.body['harness']['managed_templates']={'browser':self.browser['id']}
        self.body['harness']['browser_policy']={'allowed_hosts':['example.com']}

    def preview(self,selection=None,actor='developer'):
        return self.clients[actor].post('/console/v2/api/harness/preview-binding',json=selection or self.body['harness'],headers=self.headers[actor])

    def test_discovery_is_authorized_redacted_and_preview_has_no_allocations(self):
        root='/console/v2/api/harness/managed-templates'
        response=self.clients['developer'].get(root);self.assertEqual(response.status_code,200)
        self.assertEqual(response.json()['browser'][0]['id'],self.browser['id'])
        for private in ['config_ref','created_by','adapter_sha256']:self.assertNotIn(private,response.text)
        self.assertEqual(self.clients['reviewer'].get(root).json(),{'browser':[],'code_execution':[]})
        checked=self.preview();self.assertEqual(checked.status_code,200,checked.text)
        self.assertEqual(checked.json()['managed']['budget']['cpu'],3)
        for table in ['infra_executions','runtime_leases','capability_resource_leases','publication_harness']:
            self.assertFalse(self.store.query('SELECT * FROM '+table))
        self.assertEqual(self.clients['developer'].get('/console/v2/api/platform/providers').status_code,403)

    def test_preview_rejects_identity_csrf_bad_policy_and_wrong_profile(self):
        self.assertEqual(self.preview(actor='reviewer').status_code,403)
        self.assertEqual(self.preview(self.body['harness']|{'owner':'reviewer'}).status_code,422)
        self.assertEqual(self.clients['developer'].post('/console/v2/api/harness/preview-binding',json=self.body['harness'],headers={'Origin':'https://console.test'}).status_code,403)
        bad=copy.deepcopy(self.body['harness']);bad['browser_policy']['allowed_hosts']=['*.example.com']
        self.assertEqual(self.preview(bad).status_code,422)
        bad=copy.deepcopy(self.body['harness']);bad['managed_templates']['browser']=self.template['id']
        self.assertEqual(self.preview(bad).status_code,409)

    def test_save_refresh_publish_and_changed_draft_do_not_rewrite_old_policy(self):
        self.assertEqual(self.preview().status_code,200)
        draft=self.post('drafts',self.body,'browser-draft')
        restored=self.clients['developer'].get('/console/v2/api/conversation/drafts/'+draft['id']).json()
        self.assertEqual(restored['body']['harness']['browser_policy'],{'allowed_hosts':['example.com']})
        release=self.post('drafts/'+draft['id']+'/releases',{'expected_revision':0,'purpose':'publish'},'browser-release')
        original=release['publication']['harness']['managed']['bindings']['browser']['browser_policy']
        self.assertEqual(original,{'allowed_hosts':['example.com']})
        altered=copy.deepcopy(self.body);altered['harness']['browser_policy']['allowed_hosts']=['www.example.com']
        second=self.post('drafts',altered,'second-draft')
        changed=self.post('drafts/'+second['id']+'/releases',{'expected_revision':0,'purpose':'publish'},'second-release')
        self.assertEqual(changed['publication']['harness']['managed']['bindings']['browser']['browser_policy'],{'allowed_hosts':['www.example.com']})
        old=self.clients['developer'].get('/console/v2/api/conversation/publications/'+release['publication']['id']).json()
        self.assertEqual(old['harness']['managed']['bindings']['browser']['browser_policy'],original)

    def test_retired_template_disappears_and_release_rechecks_after_preview(self):
        self.assertEqual(self.preview().status_code,200)
        draft=self.post('drafts',self.body,'retire-draft')
        self.infra.template_action('operator',self.browser['id'],{'action':'retire','expected_revision':1},'retire-browser')
        self.assertEqual(self.clients['developer'].get('/console/v2/api/harness/managed-templates').json(),{'browser':[],'code_execution':[]})
        self.post('drafts/'+draft['id']+'/releases',{'expected_revision':0,'purpose':'publish'},'retired-release',expect=409)
