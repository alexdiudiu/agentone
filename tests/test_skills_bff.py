import unittest
from tests import test_harness_bff as fixtures
from provider.skills_api import make_router


class SkillsBFF(unittest.TestCase):
    tearDown=fixtures.HarnessBFFTests.tearDown
    post=fixtures.HarnessBFFTests.post
    def setUp(self):
        fixtures.HarnessBFFTests.setUp(self)
        self.upstream.app.include_router(make_router(self.store,self.api.user))
        self.payload={'name':'expense-review','description':'Review policy','instructions':'Cite exact policy.'}
    def read(self,path,actor='developer'):
        return self.clients[actor].get('/console/v2/api/conversation/'+path)
    def test_lifecycle_document_and_owner_isolation(self):
        d=self.post('skills',self.payload,'create');v=self.post('skills/'+d['id']+'/versions',{'expected_revision':0},'publish')
        self.assertEqual(self.read('skills/versions/'+v['id']+'/document').status_code,200)
        self.assertEqual(self.read('skills/versions/'+v['id'],'reviewer').status_code,404)
        self.post('skills/versions/'+v['id']+'/revoke',{},'revoke')
        self.assertEqual(self.read('skills/versions/'+v['id']).json()['state'],'REVOKED')
    def test_csrf_and_query_or_unknown_routes_are_rejected(self):
        self.assertEqual(self.clients['developer'].post('/console/v2/api/conversation/skills',json=self.payload,headers={'Origin':'https://console.test','Idempotency-Key':'missing'}).status_code,403)
        for path in ('skills?owner=reviewer','skills/x/delete','skills/versions/x/execute'):
            self.assertIn(self.read(path).status_code,(404,422))
        self.post('skills',self.payload|{'owner':'reviewer'},'spoof',expect=422)
    def test_static_script_is_served_and_loaded(self):
        client=self.clients['developer']
        self.assertEqual(client.get('/console/v2/static/skills.js').status_code,200)
        self.assertIn('skills.js',client.get('/console/v2/').text)
    def test_large_valid_skill_can_cross_console_boundary_and_update(self):
        payload=self.payload|{'instructions':'step\n'*1200}
        d=self.post('skills',payload,'large')
        self.post('skills/'+d['id']+'/updates',payload|{'expected_revision':0,'instructions':'next\n'*1200},'large-update')
        self.assertEqual(self.read('skills/'+d['id']).json()['instructions'],'next\n'*1200)
