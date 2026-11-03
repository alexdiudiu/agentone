import unittest
from pathlib import Path
from console.accounts import Principal
from console.v2_client import OwnerClient
from tests import test_deployments_bff as fixtures


class RuntimeBFF(unittest.TestCase):
    setUp=fixtures.DeploymentBFF.setUp
    tearDown=fixtures.DeploymentBFF.tearDown
    post=fixtures.DeploymentBFF.post
    read=fixtures.DeploymentBFF.read
    create=fixtures.DeploymentBFF.create
    def runtime(self):
        d=self.create();c=self.post('endpoints/'+d['id']+'/conversations',{},'session');cid=c['conversation_id']
        t=self.post('endpoints/'+d['id']+'/conversations/'+cid+'/turns',{'expected_version':0,'expected_workspace_revision':0,'input':{'text':'PRIVATE_BODY'}},'turn')
        return d,c,t,'conversations/'+cid+'/turns/'+t['id']+'/runtime'
    def test_authenticated_runtime_and_associated_sessions_follow_fixed_generation(self):
        d,c,t,path=self.runtime();v=self.read(path)
        self.assertEqual(v.status_code,200,v.text);self.assertEqual(v.json()['cleanup']['state'],'WAITING');self.assertNotIn('PRIVATE_BODY',v.text)
        self.store.admit();admitted=self.read(path).json();self.assertEqual(admitted['cleanup']['state'],'PENDING')
        self.assertEqual(admitted['main'][0]['template_id'],self.template['id'])
        listed=self.read('deployments/'+d['id']+'/conversations').json();self.assertEqual(listed['items'][0]['conversation_id'],c['conversation_id'])
        self.assertEqual(self.read('conversations/'+c['conversation_id']+'/turns/'+t['id']).status_code,200)
    def test_runtime_and_deployment_relationships_are_owner_scoped(self):
        d,c,t,path=self.runtime()
        self.assertEqual(self.read(path,'reviewer').status_code,404)
        self.assertEqual(self.read('deployments/'+d['id']+'/conversations','reviewer').status_code,404)
        with self.store.tx() as con:con.execute("DELETE FROM owner_grants WHERE owner='developer' AND permission='invoke'")
        self.assertEqual(self.read(path).status_code,403)
    def test_strict_read_queries_and_no_mutation_proxy(self):
        d,c,t,path=self.runtime();list_path='deployments/'+d['id']+'/conversations'
        for query in ['?before=0','?before=-1','?before=9223372036854775808','?before=1&before=2','?owner=reviewer','?before=1&token=x']:
            self.assertEqual(self.read(list_path+query).status_code,422)
        self.assertEqual(self.read(list_path+'?before=1').status_code,200)
        self.assertEqual(self.read(path+'?after_seq=0').status_code,422)
        self.post(path,{},'unsupported',expect=404)
        self.assertEqual(self.clients['developer'].get('/console/v2/api/requests').json(),[])
    def test_owner_client_allows_only_the_related_list_cursor(self):
        calls=[];client=OwnerClient(Path(self.tmp.name)/'users.json',lambda *a:calls.append(a) or {})
        who=Principal('id','developer','developer','developer');root='/agentone/v4/deployments/deploy-x/conversations'
        client.call(who,root+'?before=10')
        for path in [root+'?before=0',root+'?before=9223372036854775808',root+'?before=1&owner=x',root+'/x?before=1']:
            with self.assertRaises(ValueError):client.call(who,path)
        self.assertEqual(len(calls),1)
