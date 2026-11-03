import base64
import concurrent.futures
import hashlib
import json
import tempfile
import unittest
from unittest.mock import patch

from provider.agent_domain import AgentDomain, Missing
from provider.conversation_protocol import PROTOCOL, ContractError
from provider.conversations import Conversations
from provider.db import Store, Conflict
from provider.products import Products, Denied


class ConversationsCore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(self.tmp.name); self.store.init()
        self.users = {name: {'role': 'user', 'token': name*40, 'grants': ['register','publish','invoke','workspace_write']} for name in ['alice','bob']}
        self.store.seed_users(self.users)
        self.domain = Conversations(self.store)
        source = b'import json;print(json.dumps({"protocol":"agentone-conversation-v2","assistant_message":"hello","result":{}}))'
        self.registration = {'name':'BYO conversation', 'source_b64':base64.b64encode(source).decode(),
                             'sha256':hashlib.sha256(source).hexdigest(), 'dependency_profile':'stdlib-v1',
                             'input_mode':'text', 'prompt_mode':'external'}
        self.product = self.domain.register('alice', self.registration, 'register')
        self.policy = {'runtime_kind':'vm','timeout_seconds':180,'memory_operations':['get','put'],'mcp_tools':['runtime_info'],'model':False}
        self.pub = self.domain.publish('alice',self.product['id'],self.policy,'Original instructions','publish')
        self.conv = self.domain.create('alice',self.pub['id'],'create')
    def tearDown(self):
        self.tmp.cleanup()
    def submit(self, key='turn', conv=None, message='统计CSV'):
        conv = conv or self.conv
        value = self.domain.get('alice', conv['id'])
        workspace = AgentDomain(self.store).get_workspace('alice', conv['workspace_id'])
        return self.domain.submit('alice', conv['id'], {'expected_version':value['version'], 'expected_workspace_revision':workspace['revision'], 'input':{'text':message}}, key)
    def counts(self):
        return [self.store.query('SELECT count(*) n FROM '+table)[0]['n'] for table in ['agent_workspaces','memory_namespaces','agent_sessions','agent_service_revisions','conversations','conversation_turns','infra_executions','conversation_messages']]
    def collect(self, turn):
        eid = turn['execution_id']
        admitted = self.store.admit(); self.assertIsNotNone(admitted)
        execution, lease = admitted; self.assertEqual(execution['id'],eid)
        self.store.transition(eid,'RUNNING');self.store.job(eid,'RUNNING');self.store.transition(eid,'COLLECTING')
        return execution, lease
    def success(self, turn, total=450, files=None):
        execution, lease = self.collect(turn)
        output = {'protocol':PROTOCOL,'assistant_message':'总额'+str(total),'result':{'total':total},'checkpoint':{'total':total}}
        encoded = {}
        if files is not None:
            output['workspace_commit'] = {'files': list(files)}
            encoded = {k:base64.b64encode(v).decode() for k,v in files.items()}
        self.assertTrue(self.domain.complete(execution,output,encoded,'ok'))
        self.store.set_lease(lease['id'],'RELEASED')
        return execution, output
    def test_container_publishes_only_exact_operator_approved_version(self):
        import os
        from pathlib import Path
        approval={'approval_id':'reviewed-test','owner':'alice','version_id':self.product['version_id'],'source_sha256':self.product['sha256'],'dependency_profile':'stdlib-v1','dependency_sha256':None}
        path=Path(self.tmp.name)/'trust.json';path.write_text(json.dumps({'version':1,'approvals':[approval]}))
        with patch.dict(os.environ,{'PROVIDER_CONTAINER_TRUST':str(path)}):
            pub=self.domain.publish('alice',self.product['id'],self.policy|{'runtime_kind':'container'},'','container')
            conv=self.domain.create('alice',pub['id'],'container')
            turn=self.submit('container-turn',conv=conv)
            request=json.loads(self.store.query('SELECT request_json FROM infra_executions WHERE id=?',(turn['execution_id'],))[0]['request_json'])
            self.assertEqual(request['_container_approval'],approval)
            path.write_text(json.dumps({'version':1,'approvals':[]}))
            from provider.container_trust import enforce_execution
            with self.assertRaises(Exception):enforce_execution(self.store.query('SELECT * FROM infra_executions WHERE id=?',(turn['execution_id'],))[0])

    def test_atomic_registration_and_isolated_conversation_resources(self):
        other = self.domain.create('alice',self.pub['id'],'second')
        for key in ['id','workspace_id','memory_id','session_id','revision_id']:
            self.assertNotEqual(self.conv[key],other[key])
        self.assertEqual(self.domain.create('alice',self.pub['id'],'create')['id'],self.conv['id'])
        self.assertEqual(Products(self.store).list('alice'),[])
        with self.assertRaises(ValueError):
            Products(self.store).publish('alice',self.product['id'],self.policy,'wrong-path')
        with self.assertRaises(ValueError):
            AgentDomain(self.store).submit('alice',self.conv['revision_id'],0,{},'v1')
    def test_resource_creation_rolls_back_all_children(self):
        before = self.counts()
        with patch('provider.agent_domain.AgentDomain.revision', side_effect=RuntimeError('injected')):
            with self.assertRaises(RuntimeError):
                self.domain.create('alice',self.pub['id'],'failed')
        self.assertEqual(self.counts(),before)
    def test_atomic_turn_failure_rolls_back_execution_and_messages(self):
        before = self.counts()
        original = self.store.submit_in_tx
        def broken(*args):
            original(*args)
            raise RuntimeError('after execution insert')
        with patch.object(self.store,'submit_in_tx',side_effect=broken):
            with self.assertRaises(RuntimeError):self.submit()
        self.assertEqual(self.counts(),before)
        self.assertEqual(self.domain.get('alice',self.conv['id'])['version'],0)
    def test_concurrent_same_key_returns_one_execution_and_user_message(self):
        payload = {'expected_version':0,'expected_workspace_revision':0,'input':{'text':'hello'}}
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda _:self.domain.submit('alice',self.conv['id'],payload,'one'),range(4)))
        self.assertEqual(len({r['execution_id'] for r in results}),1)
        self.assertEqual(self.counts()[-3:],[1,1,1])
        with self.assertRaises(Conflict):
            self.domain.submit('alice',self.conv['id'],payload|{'input':{'text':'changed'}},'one')
        with self.assertRaises(Conflict):self.submit('second')
    def test_three_successful_turns_have_semantic_history_and_checkpoint(self):
        for index in range(3):
            turn = self.submit(str(index),message='question-'+str(index))
            raw = self.store.query('SELECT context_json FROM conversation_turns WHERE id=?',(turn['id'],))[0]['context_json']
            context = json.loads(raw)
            self.assertEqual(len(context['history']),index*2)
            self.assertEqual(context['snapshot']['system'],'Original instructions')
            self.assertEqual(context['checkpoint'],None if index==0 else {'total':450+index-1})
            if index:
                self.assertEqual(context['history'][0]['content'],{'text':'question-0'})
                self.assertEqual(context['history'][1]['content'],'总额450')
            self.success(turn,450+index)
        view = self.domain.get('alice',self.conv['id'])
        self.assertEqual(len(view['messages']),6)
        self.assertEqual(view['version'],6)
        self.assertEqual([t['state'] for t in view['turns']],['SUCCEEDED']*3)
    def test_success_receipt_is_atomic_idempotent_and_recoverable(self):
        turn=self.submit(); execution, output=self.success(turn)
        before=self.counts()
        self.assertTrue(self.domain.complete(execution,output,{},'retry'))
        self.assertEqual(self.counts(),before)
        with self.assertRaises(Conflict):
            self.domain.complete(execution,output|{'assistant_message':'different'},{},'')
        # Simulate a legacy reconciliation backlog after durable success.
        with self.store.tx() as con:
            con.execute("UPDATE conversation_turns SET state='ACTIVE' WHERE id=?",(turn['id'],))
            con.execute("DELETE FROM conversation_messages WHERE turn_id=? AND role='assistant'",(turn['id'],))
        restarted = Conversations(Store(self.tmp.name))
        self.assertEqual(len(restarted.get('alice',self.conv['id'])['messages']),2)
        self.assertEqual(len(restarted.get('alice',self.conv['id'])['messages']),2)
    def test_cancel_and_failure_do_not_submit_checkpoint_or_assistant(self):
        turn=self.submit();self.domain.cancel('alice',self.conv['id'],turn['id'])
        self.assertEqual(self.domain.get('alice',self.conv['id'])['turns'][0]['state'],'CANCELED')
        second=self.submit('second');execution,lease=self.collect(second)
        self.store.transition(execution['id'],'FAILED','TEST')
        self.store.set_lease(lease['id'],'RELEASED')
        third=self.submit('third')
        context=json.loads(self.store.query('SELECT context_json FROM conversation_turns WHERE id=?',(third['id'],))[0]['context_json'])
        self.assertEqual(context['history'],[]);self.assertIsNone(context['checkpoint'])
        self.assertEqual([m['role'] for m in self.domain.get('alice',self.conv['id'])['messages']],['user']*3)
    def test_cancel_before_complete_never_commits_workspace_or_result(self):
        turn=self.submit();execution,lease=self.collect(turn);self.store.cancel(execution['id'])
        output={'protocol':PROTOCOL,'assistant_message':'late','result':{},'checkpoint':{'bad':True},'workspace_commit':{'files':['late.txt']}}
        self.assertFalse(self.domain.complete(execution,output,{'late.txt':base64.b64encode(b'late').decode()},''))
        self.assertEqual(AgentDomain(self.store).get_workspace('alice',self.conv['workspace_id'])['revision'],0)
        self.assertEqual(self.store.query('SELECT * FROM conversation_results'),[])
    def test_workspace_commit_merges_named_files_and_preserves_csv(self):
        domain=AgentDomain(self.store)
        domain.update_workspace('alice',self.conv['workspace_id'],0,{'data.csv':base64.b64encode(b'amount\n450\n').decode()})
        turn=self.submit();self.success(turn,files={'report.md':b'Total: 450'})
        files=domain.get_workspace('alice',self.conv['workspace_id'])['files']
        self.assertEqual(set(files),{'data.csv','report.md'})
        self.assertEqual(base64.b64decode(files['report.md']),b'Total: 450')
    def test_failed_workspace_commit_rolls_back_success_receipt_and_message(self):
        turn=self.submit();execution,_=self.collect(turn)
        with self.assertRaises(ValueError):
            self.domain.complete(execution,{'protocol':PROTOCOL,'assistant_message':'bad','result':{},'workspace_commit':{'files':['report.md']}},{},'')
        self.assertEqual(self.store.query('SELECT * FROM conversation_results'),[])
        self.assertEqual(self.store.query('SELECT state FROM infra_executions')[0]['state'],'COLLECTING')
        self.assertEqual(len(self.domain.get('alice',self.conv['id'])['messages']),1)
    def test_cross_owner_all_paths_and_revoked_invoke_are_denied(self):
        turn=self.submit()
        for operation in [lambda:self.domain.get('bob',self.conv['id']),
                          lambda:self.domain.create('bob',self.pub['id'],'foreign'),
                          lambda:self.domain.submit('bob',self.conv['id'],{'expected_version':0,'expected_workspace_revision':0,'input':{'text':'x'}},'foreign'),
                          lambda:self.domain.cancel('bob',self.conv['id'],turn['id']),
                          lambda:self.domain.set_online('bob',self.pub['id'],0,False)]:
            with self.assertRaises(Missing):operation()
        with self.store.tx() as con:con.execute("DELETE FROM owner_grants WHERE owner='alice' AND permission='invoke'")
        with self.assertRaises(Denied):self.submit()
        with self.assertRaises(Denied):self.domain.cancel('alice',self.conv['id'],turn['id'])
    def test_offline_blocks_new_turns_and_conversations_but_retry_is_confirmable(self):
        turn=self.submit()
        self.domain.set_online('alice',self.pub['id'],0,False)
        same={'expected_version':0,'expected_workspace_revision':0,'input':{'text':'统计CSV'}}
        self.assertEqual(self.domain.submit('alice',self.conv['id'],same,'turn')['id'],turn['id'])
        with self.assertRaises(Conflict):self.domain.create('alice',self.pub['id'],'new')
        self.domain.cancel('alice',self.conv['id'],turn['id'])
        with self.assertRaises(Conflict):self.submit('new')
    def test_success_before_cancel_is_not_undone_and_unreleased_lease_blocks(self):
        turn=self.submit();execution,lease=self.collect(turn)
        self.domain.complete(execution,{'protocol':PROTOCOL,'assistant_message':'ok','result':{}},{},'')
        self.domain.cancel('alice',self.conv['id'],turn['id'])
        self.assertEqual(self.domain.get('alice',self.conv['id'])['turns'][0]['state'],'SUCCEEDED')
        with self.assertRaises(Conflict):self.submit('next')
        self.store.set_lease(lease['id'],'RELEASED');self.submit('next')
    def test_prompt_modes_and_source_hash_are_explicit(self):
        payload=self.registration|{'sha256':'0'*64}
        before=self.counts()
        with self.assertRaises(ValueError):self.domain.register('alice',payload,'bad-source')
        self.assertEqual(self.counts(),before)
        code=self.domain.register('alice',self.registration|{'name':'code','prompt_mode':'code'},'code')
        with self.assertRaises(ValueError):self.domain.publish('alice',code['id'],self.policy,'injected','invalid')
    def test_schema_init_is_repeatable_without_changing_existing_data(self):
        before=self.counts();self.store.init();self.assertEqual(self.counts(),before)
        self.assertEqual(self.store.query('SELECT max(version) n FROM schema_version')[0]['n'],22)
    def test_history_order_uses_message_sequence_when_wall_clock_moves_backward(self):
        with patch('provider.conversations.time.time',return_value=1000):
            first=self.submit('first',message='first');self.success(first,100)
        with patch('provider.conversations.time.time',return_value=100):
            second=self.submit('second',message='second');self.success(second,200)
        third=self.submit('third')
        context=json.loads(self.store.query('SELECT context_json FROM conversation_turns WHERE id=?',(third['id'],))[0]['context_json'])
        self.assertEqual([m['content']['text'] for m in context['history'] if m['role']=='user'],['first','second'])
        self.assertEqual(context['checkpoint'],{'total':200})

    def test_success_limit_rejects_next_turn_without_partial_records(self):
        for index in range(12):self.success(self.submit(str(index)))
        before=self.counts()
        with self.assertRaises(ContractError):self.submit('overflow')
        self.assertEqual(self.counts(),before)

    def test_revoked_bindings_and_model_grant_block_new_turns(self):
        with self.store.tx() as con:con.execute("UPDATE memory_bindings SET state='REVOKED' WHERE revision_id=?",(self.conv['revision_id'],))
        before=self.counts()
        with self.assertRaises(Conflict):self.submit()
        self.assertEqual(self.counts(),before)
        policy=self.policy|{'model':True}
        with self.assertRaises(Denied):self.domain.publish('alice',self.product['id'],policy,'system','no-model')
        self.users['alice']['grants'].append('model:deepseek-anthropic-v1');self.store.seed_users(self.users)
        pub=self.domain.publish('alice',self.product['id'],policy,'system','model')
        conv=self.domain.create('alice',pub['id'],'model-conversation')
        with self.store.tx() as con:con.execute("DELETE FROM owner_grants WHERE owner='alice' AND permission='model:deepseek-anthropic-v1'")
        with self.assertRaises(Denied):self.submit(conv=conv)

    def test_additive_schema6_migration_preserves_all_legacy_rows_and_files(self):
        with tempfile.TemporaryDirectory() as directory:
            store=Store(directory);store.init();store.seed_users(self.users)
            products=Products(store)
            product=products.register('alice',{k:v for k,v in self.registration.items() if k not in ('input_mode','prompt_mode')},'legacy')
            pub=products.publish('alice',product['id'],self.policy,'legacy')
            AgentDomain(store).update_workspace('alice',pub['workspace_id'],0,{'data.csv':base64.b64encode(b'amount\n123\n').decode()})
            eid=products.submit('alice',pub['id'],{'expected_workspace_revision':1,'input':{'legacy':True}},'legacy-run')
            store.cancel(eid);store.artifact(eid,'report.md',b'legacy artifact')
            # Construct an isolated schema6 fixture; never modify a deployed DB.
            tables=['product_lifecycle','conversation_cleanup','lifecycle_audit','draft_releases','agent_drafts','version_loop','conversation_messages','conversation_results','conversation_turns','conversations','conversation_publications','conversation_versions']
            with store.tx() as con:
                for table in tables:con.execute('DROP TABLE '+table)
                con.execute('DELETE FROM schema_version WHERE version>=7')
            def legacy_rows():
                with store.tx() as con:
                    names=[r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name!='schema_version'") if r[0] not in tables]
                    return {name:[tuple(r) for r in con.execute('SELECT * FROM '+name+' ORDER BY rowid')] for name in names}
            before=legacy_rows()
            artifact=store.query('SELECT path FROM artifacts')[0]['path']
            from pathlib import Path
            original=(Path(directory)/artifact).read_bytes()
            store.init();self.assertEqual(legacy_rows(),before)
            store.init();self.assertEqual(legacy_rows(),before)
            self.assertEqual((Path(directory)/artifact).read_bytes(),original)
            self.assertEqual(products.get('alice',pub['id'])['workspace']['revision'],1)
            self.assertEqual(store.query('SELECT max(version) n FROM schema_version')[0]['n'],22)

    def test_other_conversation_never_inherits_history_or_checkpoint(self):
        self.success(self.submit(),999)
        other=self.domain.create('alice',self.pub['id'],'independent')
        turn=self.submit('first',conv=other,message='fresh conversation')
        context=json.loads(self.store.query('SELECT context_json FROM conversation_turns WHERE id=?',(turn['id'],))[0]['context_json'])
        self.assertEqual(context['history'],[]);self.assertIsNone(context['checkpoint'])
        self.assertEqual(context['workspace']['id'],other['workspace_id'])

    def test_legacy_and_v2_publications_share_owner_quota(self):
        for index in range(7):self.domain.publish('alice',self.product['id'],self.policy,'system',str(index))
        legacy=Products(self.store).register('alice',{k:v for k,v in self.registration.items() if k not in ('input_mode','prompt_mode')},'legacy')
        from provider.agent_domain import Quota
        before=self.counts()
        with self.assertRaises(Quota):Products(self.store).publish('alice',legacy['id'],self.policy,'overflow')
        with self.assertRaises(Quota):self.domain.publish('alice',self.product['id'],self.policy,'system','overflow')
        self.assertEqual(self.counts(),before)

    def test_late_completion_failure_rolls_back_workspace_execution_and_receipt(self):
        turn=self.submit();execution,_=self.collect(turn)
        output={'protocol':PROTOCOL,'assistant_message':'ok','result':{},'checkpoint':{'total':123},'workspace_commit':{'files':['report.md']}}
        with patch.object(self.store,'event',side_effect=RuntimeError('injected after writes')):
            with self.assertRaises(RuntimeError):self.domain.complete(execution,output,{'report.md':base64.b64encode(b'report').decode()},'')
        self.assertEqual(AgentDomain(self.store).get_workspace('alice',self.conv['workspace_id'])['revision'],0)
        self.assertEqual(self.store.query('SELECT state FROM infra_executions')[0]['state'],'COLLECTING')
        self.assertEqual(self.store.query('SELECT * FROM conversation_results'),[])
        self.assertEqual(self.store.query('SELECT * FROM artifacts'),[])
        self.assertEqual(len(self.domain.get('alice',self.conv['id'])['messages']),1)

    def test_old_runner_rejects_v2_instead_of_running_it_as_single_turn(self):
        turn=self.submit();execution=self.store.query('SELECT * FROM infra_executions WHERE id=?',(turn['execution_id'],))[0]
        with self.assertRaisesRegex(ValueError,'v2 Runner'):AgentDomain(self.store).prepare(execution)

if __name__=='__main__':
    unittest.main(verbosity=2)
