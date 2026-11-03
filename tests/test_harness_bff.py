import base64
import importlib
import io
import json
import os
import secrets
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from fastapi import FastAPI
from fastapi.testclient import TestClient

from console.accounts import Accounts
from console.v2_app import create_app
from console.v2_client import OwnerClient
from provider.db import Store
from provider.harness_contract import catalog
from provider.infra_configuration import catalog as infra_catalog
from provider.infra_control import InfraControl


class HarnessBFFTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();root=Path(self.tmp.name)
        self.store=Store(root/'provider');self.store.init()
        self.records={name:{'role':'user','token':secrets.token_urlsafe(32),'grants':['register','publish','invoke','workspace_write']} for name in ['developer','reviewer']}
        self.records['operator']={'role':'user','token':secrets.token_urlsafe(32),'grants':['platform:manage']}
        self.store.seed_users(self.records)
        self.was_loaded='provider.api' in sys.modules
        with patch.dict(os.environ,{'PROVIDER_DATA':str(root/'provider')}):self.api=importlib.import_module('provider.api')
        self.patch=patch.object(self.api,'store',self.store);self.patch.start()
        from provider.harness_api import make_router as harness_router
        from provider.conversation_api import make_router as conversation_router
        provider=FastAPI();provider.include_router(harness_router(self.store,self.api.user));provider.include_router(conversation_router(self.store,self.api.user))
        self.upstream=TestClient(provider)
        def transport(path,method,payload,headers):
            response=self.upstream.request(method,path,json=payload,headers=headers)
            if response.status_code>=400:raise HTTPError('http://fixture.invalid',response.status_code,'private upstream error',{},io.BytesIO(response.content))
            return response.json()
        credentials=root/'users.json';credentials.write_text(json.dumps(self.records))
        self.accounts=Accounts(root/'identity');password=secrets.token_urlsafe(24)
        for name in ['developer','reviewer']:self.accounts.create(name,password,name,'admin' if name=='reviewer' else 'developer')
        app=create_app(self.accounts,('https://console.test',),client=OwnerClient(credentials,transport))
        self.clients={};self.headers={}
        for name in ['developer','reviewer']:
            client=TestClient(app,base_url='https://console.test');self.clients[name]=client
            login=client.post('/console/v2/api/login',json={'username':name,'password':password},headers={'Origin':'https://console.test'})
            self.headers[name]={'Origin':'https://console.test','X-CSRF-Token':login.json()['csrf']}
        self.infra=InfraControl(self.store,lambda kinds:{kind:{'ok':True,'managed_instances':0} for kind in kinds})
        self.provider=self.infra.create_provider('operator',{'name':'Main','adapter':'local-sandbox-v1','config_ref':'local-lab','runtime_kinds':['vm']},'provider')
        self.template=self.infra.create_template('operator',self.provider['id'],infra_catalog()['profiles'][2],'template')
        self.infra.provider_action('operator',self.provider['id'],{'action':'verify','expected_revision':0},'verify')
        self.infra.template_action('operator',self.template['id'],{'action':'verify','expected_revision':0},'verify-template')
        self.infra.provider_action('operator',self.provider['id'],{'action':'enable','expected_revision':1},'enable')
        c=catalog();selection={'template_id':self.template['id'],'declaration':{'harness_id':'byo-python-v2','protocol':'agentone-conversation-v2',
            'dependency_profile':'stdlib-v1','catalog_sha256':c['catalog_sha256'],'capabilities':[
                {'capability_id':'memory','implementation_id':c['capabilities']['memory']['implementation_id'],'operations':['get']}]}}
        self.body={'name':'Bound Agent','mode':'byo','source_b64':base64.b64encode(b'print("must not execute on save")').decode(),'dependency_profile':'stdlib-v1',
            'input_mode':'text','prompt_mode':'external','system':'','policy':{'runtime_kind':'vm','timeout_seconds':180,'memory_operations':['get'],'mcp_tools':[],'model':False},'harness':selection}

    def tearDown(self):
        for client in self.clients.values():client.close()
        self.upstream.close();self.patch.stop()
        if not self.was_loaded:sys.modules.pop('provider.api',None)
        self.tmp.cleanup()

    def post(self,path,body,key,actor='developer',expect=200):
        response=self.clients[actor].post('/console/v2/api/conversation/'+path,json=body,headers=self.headers[actor]|{'Idempotency-Key':key})
        self.assertEqual(response.status_code,expect,response.text)
        if response.status_code<400:self.clients[actor].post('/console/v2/api/requests/'+key+'/ack',json={},headers=self.headers[actor])
        return response.json()

    def test_ordinary_author_discovers_templates_without_platform_management(self):
        client=self.clients['developer']
        templates=client.get('/console/v2/api/harness/templates');self.assertEqual(templates.status_code,200)
        self.assertEqual(templates.json()[0]['id'],self.template['id'])
        self.assertNotIn('config_ref',templates.text);self.assertNotIn('created_by',templates.text)
        self.assertEqual(client.get('/console/v2/api/platform/providers').status_code,403)
        self.assertEqual(client.get('/console/v2/api/harness/catalog').status_code,200)
        self.assertEqual(client.post('/console/v2/api/harness/preview',json=self.body['harness']['declaration'],headers=self.headers['developer']).status_code,200)
        self.assertEqual(client.get('/console/v2/api/requests').json(),[])

    def test_draft_release_and_conversation_keep_binding_and_owner_isolation(self):
        draft=self.post('drafts',self.body,'draft',expect=200)
        release=self.post('drafts/'+draft['id']+'/releases',{'expected_revision':0,'purpose':'publish'},'publish',expect=200)
        replay=self.post('drafts/'+draft['id']+'/releases',{'expected_revision':0,'purpose':'publish'},'publish',expect=200)
        self.assertEqual(release,replay)
        pub=release['publication'];self.assertIn('harness',pub)
        conv=self.post('publications/'+pub['id']+'/conversations',{},'conversation',expect=200)
        restored=self.clients['developer'].get('/console/v2/api/conversation/conversations/'+conv['id']).json()
        self.assertEqual(restored['publication']['harness']['binding_sha256'],pub['harness']['binding_sha256'])
        self.assertEqual(self.clients['reviewer'].get('/console/v2/api/conversation/publications/'+pub['id']).status_code,404)
        self.assertEqual(len(self.store.query('SELECT * FROM publication_harness')),1)
        self.assertEqual(self.store.query('SELECT * FROM infra_executions'),[])

    def test_preview_csrf_and_silent_legacy_downgrade_are_rejected(self):
        client=self.clients['developer'];root='/console/v2/api/harness/preview'
        self.assertEqual(client.post(root,json=self.body['harness']['declaration'],headers={'Origin':'https://console.test'}).status_code,403)
        self.assertEqual(client.post(root,json=self.body['harness']['declaration']|{'owner':'reviewer'},headers=self.headers['developer']).status_code,422)
        draft=self.post('drafts',self.body,'draft',expect=200)
        body={k:v for k,v in self.body.items() if k!='harness'}
        self.post('drafts/'+draft['id'],{'expected_revision':0,'body':body},'downgrade',expect=422)
        restored=client.get('/console/v2/api/conversation/drafts/'+draft['id']).json()
        self.assertEqual(restored['body']['harness'],self.body['harness'])

    def test_release_rechecks_template_after_side_effect_free_preview(self):
        client=self.clients['developer']
        self.assertEqual(client.post('/console/v2/api/harness/preview',json=self.body['harness']['declaration'],headers=self.headers['developer']).status_code,200)
        draft=self.post('drafts',self.body,'draft',expect=200)
        self.infra.template_action('operator',self.template['id'],{'action':'retire','expected_revision':1},'retire')
        self.post('drafts/'+draft['id']+'/releases',{'expected_revision':0,'purpose':'publish'},'publish',expect=409)
        self.assertEqual(self.store.query('SELECT * FROM agent_products'),[])
        self.assertEqual(self.store.query('SELECT * FROM publication_harness'),[])


if __name__=='__main__':unittest.main(verbosity=2)
