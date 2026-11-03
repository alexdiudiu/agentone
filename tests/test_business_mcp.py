import json,unittest
from unittest.mock import patch
from provider.business_backend import BusinessBackend
from provider.business_calls import BusinessCalls
from provider.business_contract import request,policy
from provider.db import Conflict
from provider.products import Denied
from provider.harness_contract import CAPABILITIES,catalog
from provider import business_backend
from tests import test_harness_bindings as fixtures

POLICY={'policy_id':'PUBLIC-TEST-POLICY','version':'1','limits_cents':{'hotel':50000,'meal':10000,'taxi':20000}}

class BusinessTests(unittest.TestCase):
    setUp=fixtures.HarnessBindingTests.setUp
    tearDown=fixtures.HarnessBindingTests.tearDown
    infra_action=fixtures.HarnessBindingTests.infra_action
    selection=fixtures.HarnessBindingTests.selection
    def running(self):
        backend=BusinessBackend(POLICY)
        p=patch.object(business_backend,'BACKEND',backend);p.start();self.addCleanup(p.stop)
        p=patch.dict(CAPABILITIES,{'mcp_business':CAPABILITIES['mcp_business']|{'state':'implemented'}});p.start();self.addCleanup(p.stop)
        with self.store.tx() as con:con.execute("INSERT INTO owner_grants VALUES('alice','capability:business_mcp')")
        selected=self.selection();selected['declaration']['capabilities'].append({'capability_id':'mcp_business','implementation_id':catalog()['capabilities']['mcp_business']['implementation_id'],'operations':['expense_check']})
        pub=self.domain.publish('alice',self.product['id'],self.policy,'','business',harness=selected)
        conv=self.domain.create('alice',pub['id'],'conv')
        self.domain.submit('alice',conv['id'],{'expected_version':0,'expected_workspace_revision':0,'input':{'text':'Hotel 600 CNY'}},'turn')
        execution,lease=self.store.admit();self.store.set_lease(lease['id'],'READY');self.store.transition(execution['id'],'RUNNING')
        return backend,pub,conv,execution['id'],lease['id']
    def payload(self,seq=1):return {'seq':seq,'op':'mcp_business.call','tool':'expense_check','arguments':{'category':'hotel','amount_cents':60000}}
    def test_fixed_binding_durable_replay_and_permission_revocation(self):
        backend,pub,conv,eid,lid=self.running();sent=[]
        def invoke(_self,value,check):sent.append(value);return {'result':{'status':'OVER_LIMIT','policy_id':POLICY['policy_id']}}
        with patch.object(BusinessBackend,'__call__',invoke):
            calls=BusinessCalls(self.store);result=calls.call(eid,lid,self.payload())
            self.assertTrue(result['ok']);self.assertEqual(result,calls.call(eid,lid,self.payload()));self.assertEqual(len(sent),1)
            with self.store.tx() as con:con.execute("DELETE FROM owner_grants WHERE owner='alice' AND permission='capability:business_mcp'")
            with self.assertRaises(Denied):calls.call(eid,lid,self.payload())
        self.assertEqual(pub['harness']['business_mcp']['connection_id'],'business-policy-stdio-v1')
    def test_policy_drift_and_conversation_binding_revocation_fail_closed(self):
        backend,pub,conv,eid,lid=self.running();backend.config['limits_cents']['hotel']=1
        with self.assertRaises(Conflict):BusinessCalls(self.store).call(eid,lid,self.payload())
        backend.config['limits_cents']['hotel']=50000
        with self.store.tx() as con:con.execute("UPDATE external_bindings SET state='REVOKED' WHERE revision_id=? AND kind='mcp_business'",(conv['revision_id'],))
        with self.assertRaises(Denied):BusinessCalls(self.store).call(eid,lid,self.payload())
    def test_unknown_result_is_not_resent_and_blocks_next_operation(self):
        _,_,_,eid,lid=self.running();sent=[]
        def fail(_self,value,check):sent.append(value);raise TimeoutError()
        with patch.object(BusinessBackend,'__call__',fail):
            calls=BusinessCalls(self.store);response=calls.call(eid,lid,self.payload());self.assertEqual(response['error'],'RESULT_UNKNOWN')
            self.assertEqual(calls.call(eid,lid,self.payload())['error'],'RESULT_UNKNOWN');self.assertEqual(len(sent),1)
            with self.assertRaises(Conflict):calls.call(eid,lid,self.payload(2))
    def test_invalid_inputs_and_operator_policy(self):
        for value in [self.payload()|{'arguments':{'category':'hotel','amount_cents':True}},self.payload()|{'tool':'shell'},self.payload()|{'arguments':{'category':'hotel','amount_cents':-1}}]:
            wire=value|{'op':'mcp.call'}
            with self.assertRaises(ValueError):request(wire)
        for value in [POLICY|{'url':'https://bad.test'},POLICY|{'limits_cents':{'hotel':True,'meal':1,'taxi':1}}]:
            with self.assertRaises(ValueError):policy(value)
    def test_preview_exposes_policy_identity_and_digest_without_rule_values(self):
        self.running()
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from provider.harness_api import make_router
        selected=self.selection()
        selected['declaration']['capabilities'].append({'capability_id':'mcp_business','implementation_id':catalog()['capabilities']['mcp_business']['implementation_id'],'operations':['expense_check']})
        app=FastAPI();app.include_router(make_router(self.store,lambda:{'id':'alice'}))
        with TestClient(app) as client:
            response=client.post('/agentone/v3/harness/preview-binding',json=selected)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['business_mcp']['policy_id'],POLICY['policy_id'])
        self.assertNotIn('limits_cents',response.text)
