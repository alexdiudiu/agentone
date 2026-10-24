"""Worker boundary tests use a test Adapter, never execute Agent code on the host."""
import ast
import base64
import copy
import hashlib
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests import test_conversations_core as core
from provider.conversation_protocol import PROTOCOL, validate_context, encode, CONTEXT_BYTES
from provider.conversation_transport import APPEND, VERIFY, put_context
from provider.worker import Worker
from provider.conversations import Conversations


class Instance:
    def __init__(self):
        self.id='test-instance';self.files={};self.fail_chunk=False;self.destroyed=False
    def start(self):pass
    def exec_run(self,args):
        from provider.capability_mailbox import READ, READ_V2
        if args[3] in (READ, READ_V2):
            return SimpleNamespace(exit_code=0,output=b'null')
        if args[3]==APPEND:
            raw=self.files['conversation-chunk.bin']
            if self.fail_chunk or hashlib.sha256(raw).hexdigest()!=args[4]:return SimpleNamespace(exit_code=1,output=b'')
            self.files['agent-input.json']+=raw
        elif args[3]==VERIFY:
            if hashlib.sha256(self.files['agent-input.json']).hexdigest()!=args[4]:return SimpleNamespace(exit_code=1,output=b'')
        return SimpleNamespace(exit_code=0,output=b'')


class Adapter:
    def __init__(self):self.instances=[];self.invalid=False
    def create(self,lease):
        instance=Instance();self.instances.append(instance);return instance
    def put_file(self,instance,name,data):
        assert len(data)<=40000
        instance.files[name]=data
    def get_file(self,instance,name):return instance.files[name]
    def start_job(self,instance,delay):
        # Deterministic test result, NOT execution of uploaded source or the guest Runner.
        context=json.loads(instance.files['agent-input.json'])
        result={'protocol':PROTOCOL,'assistant_message':'Reply to '+context['input']['text'],
                'result':{'history_messages':len(context['history'])},
                'checkpoint':{'question':context['input']['text']}}
        if self.invalid:result['protocol']='agentone-python-v1'
        instance.files['agent-result.json']=json.dumps(result).encode()
        instance.files['job.log']=b'TEST_ADAPTER_NOT_A_REAL_GUEST'
        return instance
    def job_state(self,job):return {'Running':False,'ExitCode':0}
    def destroy(self,lease):self.instances[-1].destroyed=True


def large_context():
    root=Path(__file__).resolve().parents[1]
    value=json.loads((root/'docs/v0.2/contracts/conversation-input.example.json').read_text())
    value['snapshot']['system']='s'*4096;value['input']={'text':'u'*4096}
    value['history']=[m for _ in range(3) for m in [{'role':'user','content':{'text':'u'*2000}},{'role':'assistant','content':'a'*7800}]]
    value['checkpoint']={'state':'c'*7500}
    return encode(validate_context(value),CONTEXT_BYTES)

class ConversationExecution(unittest.TestCase):
    setUp = core.ConversationsCore.setUp
    tearDown = core.ConversationsCore.tearDown
    submit = core.ConversationsCore.submit

    def test_worker_three_turn_dispatch_and_source_transfer(self):
        adapter=Adapter();worker=Worker(self.store,{'vm':adapter})
        for index in range(3):
            turn=self.submit(str(index),message='question-'+str(index));worker.tick()
            instance=adapter.instances[-1]
            context=validate_context(json.loads(instance.files['agent-input.json']))
            self.assertEqual(len(context['history']),index*2)
            self.assertEqual(context['checkpoint'],None if index==0 else {'question':'question-'+str(index-1)})
            self.assertIn(b'CONVERSATION_CONTRACT_COMPLETED',instance.files['analyze.py'])
            self.assertIn('conversation_protocol.py',instance.files)
            self.assertTrue(instance.destroyed)
            self.assertEqual(self.domain.get('alice',self.conv['id'])['turns'][-1]['state'],'SUCCEEDED')
        self.assertEqual(len(self.domain.get('alice',self.conv['id'])['messages']),6)
        self.assertEqual(self.store.query("SELECT * FROM runtime_leases WHERE state!='RELEASED'"),[])


    def test_wrong_output_protocol_fails_and_releases_without_assistant(self):
        adapter=Adapter();adapter.invalid=True
        self.submit();Worker(self.store,{'vm':adapter}).tick()
        value=self.domain.get('alice',self.conv['id'])
        self.assertEqual(value['turns'][0]['state'],'FAILED')
        self.assertEqual([m['role'] for m in value['messages']],['user'])
        self.assertTrue(adapter.instances[0].destroyed)


    def test_prepare_checks_source_snapshot_and_owner_before_transfer(self):
        turn=self.submit();execution,_=self.store.admit()
        source,context,files=self.domain.prepare(execution)
        self.assertEqual(hashlib.sha256(source).hexdigest(),self.registration['sha256'])
        self.assertEqual(context['capabilities']['memory']['operations'],['get','put'])
        with self.store.tx() as con:
            con.execute("UPDATE workspace_snapshots SET files_json=? WHERE workspace_id=? AND revision=0",(json.dumps({'injected.txt':base64.b64encode(b'bad').decode()}),self.conv['workspace_id']))
        with self.assertRaisesRegex(ValueError,'snapshot integrity'):self.domain.prepare(execution)


    def test_large_context_chunks_and_checksum_rejection(self):
        raw=large_context();self.assertGreater(len(raw),40000)
        instance=Instance();adapter=Adapter()
        put_context(instance,adapter,raw)
        self.assertEqual(instance.files['agent-input.json'],raw)
        bad=Instance();bad.fail_chunk=True
        with self.assertRaisesRegex(ValueError,'chunk rejected'):put_context(bad,adapter,raw)
        calls=[]
        def cancel():
            calls.append(1)
            if len(calls)==2:raise RuntimeError('canceled')
        with self.assertRaisesRegex(RuntimeError,'canceled'):put_context(Instance(),adapter,raw,cancel)


    def test_guest_runner_syntax_and_contract_metadata_are_strict(self):
        root=Path(__file__).resolve().parents[1]
        for name in ['provider/conversation_runner.py','provider/conversation_protocol.py','examples/conversation_csv/agent.py']:
            ast.parse((root/name).read_text())
        self.submit();execution,_=self.store.admit();_,context,_=self.domain.prepare(execution)
        bad=copy.deepcopy(context);bad['capabilities']['memory']['client_path']='/host/secrets'
        with self.assertRaises(ValueError):validate_context(bad)
        bad=copy.deepcopy(context);bad['capabilities']['model']={'client_path':'/workspace/capability_client.py','token':'PRIVATE'}
        with self.assertRaises(ValueError):validate_context(bad)
