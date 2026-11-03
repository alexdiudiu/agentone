import os,unittest
from pathlib import Path
from unittest.mock import patch
from provider.knowledge_api import make_router
from provider.memory_forget import ForgetLedger
from tests import test_harness_bff as fixtures

class KnowledgeBFF(unittest.TestCase):
    tearDown=fixtures.HarnessBFFTests.tearDown
    post=fixtures.HarnessBFFTests.post
    def setUp(self):
        fixtures.HarnessBFFTests.setUp(self)
        folder=Path(self.tmp.name)/'knowledge-ledger';ForgetLedger.initialize(folder)
        p=patch.dict(os.environ,{'PROVIDER_KNOWLEDGE_LEDGER':str(folder)});p.start();self.addCleanup(p.stop)
        self.upstream.app.include_router(make_router(self.store,self.api.user))
    def read(self,path,actor='developer'):return self.clients[actor].get('/console/v2/api/conversation/'+path)
    def test_owner_lifecycle_search_and_journal_scrub(self):
        d=self.post('knowledge',{'title':'Test policy','text':'The hotel limit is 500 CNY.'},'create')
        self.assertEqual(self.read('knowledge/'+d['id'],'reviewer').status_code,404)
        matches=self.post('knowledge/search',{'version_ids':[d['version_id']],'query':'hotel'},'search')
        self.assertEqual(matches['matches'][0]['version_id'],d['version_id'])
        self.post('knowledge/'+d['id']+'/delete',{'expected_revision':0},'delete')
        self.assertEqual(self.read('knowledge/versions/'+d['version_id']).status_code,409)
        with self.accounts.tx() as con:
            self.assertEqual(con.execute("SELECT payload FROM product_requests WHERE request_key='create'").fetchone()[0],'{}')
    def test_strict_identity_fields_and_route_bounds(self):
        self.post('knowledge',{'title':'Test','text':'hello','owner':'reviewer'},'invalid',expect=422)
        for path in ('knowledge?owner=reviewer','knowledge/x/raw','knowledge/versions/x?unsafe=1'):
            self.assertIn(self.read(path).status_code,(404,422))
    def test_large_valid_document_crosses_console_boundary_but_oversize_is_rejected(self):
        payload={'title':'Large policy','text':'policy '*2200}
        d=self.post('knowledge',payload,'large')
        self.post('knowledge/'+d['id']+'/versions',payload|{'expected_revision':0},'large-update')
        self.assertEqual(len(self.read('knowledge/'+d['id']).json()['versions']),2)
        response=self.clients['developer'].post('/console/v2/api/conversation/knowledge',json=payload|{'text':'x'*30000},headers=self.headers['developer']|{'Idempotency-Key':'too-big'})
        self.assertEqual(response.status_code,413)
        self.assertEqual(len(self.store.query('SELECT * FROM knowledge_documents')),1)
