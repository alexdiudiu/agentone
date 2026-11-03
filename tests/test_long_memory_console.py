import json
import unittest
from fastapi import HTTPException
from console.memory_journal import MemoryJournal
from console.accounts import Principal
from provider.long_memory import LongMemory
from tests import test_memory_governance as fixtures

class LongMemoryConsole(unittest.TestCase):
    def setUp(self):fixtures.GovernanceBFF.setUp(self)
    def req(self,body,key='mutation',actor='developer',headers=True):
        h=(self.headers[actor] if headers else {})|{'Idempotency-Key':key}
        return self.clients[actor].post(self.root+'/actions',json=body,headers=h)
    def ack(self,key):return self.clients['developer'].post('/console/v2/api/long-memory/requests/'+key+'/ack',json={},headers=self.headers['developer'])
    def pending(self):return self.clients['developer'].get('/console/v2/api/long-memory/requests').json()['requests']
    def test_edit_delete_and_reserved_keys_use_body_not_paths(self):
        result=self.req({'action':'put','record_key':'..','expected_revision':0,'value':{'private':'pending-copy'}})
        self.assertEqual(result.status_code,200,result.text);self.assertNotIn('value',result.json())
        self.assertEqual(len(self.pending()),1);self.assertEqual(self.ack('mutation').status_code,200)
        with self.accounts.tx() as con:
            row=con.execute("SELECT payload,state FROM memory_requests WHERE request_key='mutation'").fetchone();self.assertIsNone(row['payload']);self.assertEqual(row['state'],'ACK')
        read=self.clients['developer'].post(self.root+'/lookup',json={'record_key':'..'},headers=self.headers['developer'])
        self.assertEqual(read.json()['value'],{'private':'pending-copy'})
        preview=self.clients['developer'].post(self.root+'/lookup',json={'record_key':'..','view':'forget-preview'},headers=self.headers['developer'])
        self.assertEqual(preview.status_code,200);self.assertFalse(preview.json()['console_owner_has_pending'])
        result=self.req({'action':'delete','record_key':'..','expected_revision':1},'delete')
        self.assertEqual(result.status_code,200,result.text);self.ack('delete')
        self.assertEqual(LongMemory(self.store).get('developer',self.agent,'..')['state'],'DELETED')
    def test_csrf_identity_and_strict_fields(self):
        body={'action':'put','record_key':'new','value':42,'expected_revision':0}
        self.assertEqual(self.req(body,headers=False).status_code,403)
        self.assertEqual(self.req(body,actor='reviewer').status_code,404)
        for extra in ({'owner':'reviewer'},{'writer_id':'injected'},{'namespace_id':'injected'},{'expected_revision':True}):
            self.assertEqual(self.req(body|extra).status_code,422)
        self.assertEqual(self.req({'action':'create','value':'unexpected'}).status_code,422)
        self.assertEqual(self.pending(),[])
    def test_stale_revision_is_definite_and_pending_payload_is_cleared(self):
        response=self.req({'action':'put','record_key':'fact','expected_revision':0,'value':'stale'},'stale')
        self.assertEqual(response.status_code,409)
        self.assertEqual(self.pending(),[])
        with self.accounts.tx() as con:self.assertIsNone(con.execute("SELECT payload FROM memory_requests WHERE request_key='stale'").fetchone()[0])
        self.assertEqual(LongMemory(self.store).get('developer',self.agent,'fact')['value'],'private-value')
    def test_unknown_commit_is_confirmed_with_original_key_then_scrubbed(self):
        # The BFF client is shared by routes; interrupt only the action response after upstream commits.
        from console.v2_client import OwnerClient
        calls=[];real=OwnerClient.call
        def interrupted(client,principal,path,method='GET',payload=None,key=None,**kwargs):
            result=real(client,principal,path,method,payload,key,**kwargs)
            if path.endswith('/actions'):
                calls.append(key)
                if len(calls)==1:raise OSError('fixture lost response')
            return result
        from unittest.mock import patch
        body={'action':'put','record_key':'unknown','value':{'confirmed':True},'expected_revision':0}
        with patch.object(OwnerClient,'call',interrupted):
            self.assertEqual(self.req(body,'original').status_code,502)
            self.assertEqual(len(self.pending()),1)
            self.assertEqual(self.req(body,'blind-retry').status_code,409)
            confirmed=self.clients['developer'].post('/console/v2/api/long-memory/requests/original/confirm',json={},headers=self.headers['developer'])
            self.assertEqual(confirmed.status_code,200,confirmed.text);self.ack('original')
        self.assertEqual(calls,['original','original'])
        self.assertEqual(LongMemory(self.store).get('developer',self.agent,'unknown')['revision'],1)
        with self.accounts.tx() as con:self.assertIsNone(con.execute("SELECT payload FROM memory_requests WHERE request_key='original'").fetchone()[0])
    def test_write_revocation_blocks_original_confirmation_and_clears_plaintext(self):
        body={'action':'put','record_key':'revoked','value':'private','expected_revision':0}
        # Resolve the real account ID without exposing credentials.
        with self.accounts.tx() as con:account=con.execute("SELECT id FROM accounts WHERE username='developer'").fetchone()[0]
        who=Principal(account,'developer','developer','developer');journal=MemoryJournal(self.accounts);journal.reserve(who,'revoked',self.agent,body)
        with self.store.tx() as con:con.execute("DELETE FROM owner_grants WHERE owner='developer' AND permission='memory:write'")
        response=self.clients['developer'].post('/console/v2/api/long-memory/requests/revoked/confirm',json={},headers=self.headers['developer'])
        self.assertEqual(response.status_code,403);self.assertEqual(self.pending(),[])
        with self.accounts.tx() as con:self.assertIsNone(con.execute("SELECT payload FROM memory_requests WHERE request_key='revoked'").fetchone()[0])
    def test_readonly_controls_and_pagination(self):
        with self.store.tx() as con:con.execute("DELETE FROM owner_grants WHERE owner='developer' AND permission='memory:write'")
        self.assertFalse(self.clients['developer'].get(self.root).json()['can_write'])
        page=self.clients['developer'].get(self.root+'/records?after=&limit=1&include_deleted=true')
        self.assertEqual(page.status_code,200,page.text);self.assertEqual(len(page.json()['records']),1);self.assertIsNotNone(page.json()['next_after'])
        self.assertEqual(self.req({'action':'delete','record_key':'fact','expected_revision':1}).status_code,403)

    def test_pending_journal_blocks_same_owner_other_account_and_survives_reopen(self):
        with self.accounts.tx() as con:account=con.execute("SELECT id FROM accounts WHERE username='developer'").fetchone()[0]
        who=Principal(account,'developer','developer','developer')
        journal=MemoryJournal(self.accounts);body={'action':'put','record_key':'pending','expected_revision':0,'value':'private-pending'}
        journal.reserve(who,'first',self.agent,body)
        second=Principal('another-account','alias','developer','developer')
        with self.assertRaises(HTTPException):journal.reserve(second,'other',self.agent,body)
        reopened=MemoryJournal(self.accounts);self.assertEqual(reopened.get(who,'first'),(self.agent,body))
        self.assertEqual(list(reopened.pending(second)),[])
        reopened.ack(who,'first')
        with self.accounts.tx() as con:self.assertIsNone(con.execute("SELECT payload FROM memory_requests WHERE request_key='first'").fetchone()[0])
    def test_explicit_namespace_creation_and_static_ui_script(self):
        from provider.conversations import Conversations
        import base64,hashlib
        source=b'print(1)'
        other=Conversations(self.store).register('developer',{'name':'New namespace Agent','source_b64':base64.b64encode(source).decode(),'sha256':hashlib.sha256(source).hexdigest(),'dependency_profile':'stdlib-v1','input_mode':'text','prompt_mode':'external'},'new-agent')['id']
        response=self.clients['developer'].post('/console/v2/api/long-memory/'+other+'/actions',json={'action':'create'},headers=self.headers['developer']|{'Idempotency-Key':'create-space'})
        self.assertEqual(response.status_code,200,response.text);self.ack('create-space')
        self.assertEqual(LongMemory(self.store).info('developer',other)['active_records'],0)
        self.assertEqual(self.clients['developer'].get('/console/v2/static/long_memory.js').status_code,200)
