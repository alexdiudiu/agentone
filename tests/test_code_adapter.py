import base64
import json
import tempfile
import unittest
from unittest.mock import Mock,patch

import docker
from provider.adapter import IMAGE,LABEL
from provider.code_adapter import CodeAdapter,PROFILE,validate_source
from provider.code_runtime import RUN,READ


class Containers:
    def __init__(self):self.current=None;self.options=None
    def get(self,name):
        if self.current is None:raise docker.errors.NotFound('missing')
        return self.current
    def create(self,image,**options):
        self.options=options
        c=Mock(id='code-instance',labels=options['labels'],status='running')
        c.exec_run.return_value=Mock(exit_code=0,output=json.dumps({'data':base64.b64encode(b'42\n').decode(),'truncated':False}).encode())
        c.remove.side_effect=lambda **kw:setattr(self,'current',None)
        self.current=c;return c


class CodeAdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.client=Mock();self.client.containers=Containers()
        self.client.api.exec_create.return_value={'Id':'job'}
        self.client.api.exec_inspect.return_value={'Running':False,'ExitCode':0}
        self.adapter=CodeAdapter(self.tmp.name,self.client)
        self.row={'id':'lease-code','execution_id':'execution','instance_name':'code-test','purpose':'code','runtime_kind':'container','template':dict(PROFILE)}
    def create(self):self.row.update(self.adapter.create(self.row))

    def test_code_template_has_no_network_mounts_secrets_or_privileges(self):
        self.create();options=self.client.containers.options
        self.client.images.get.assert_called_once_with(IMAGE)
        for k,v in {'network_mode':'none','read_only':True,'user':'65532:65532','cap_drop':['ALL'],'pids_limit':64,'mem_limit':'512m','nano_cpus':1000000000}.items():self.assertEqual(options[k],v)
        self.assertEqual(options['security_opt'],['no-new-privileges:true'])
        self.assertEqual(options['environment'],{'HOME':'/tmp'})
        for key in ('volumes','ports','privileged','devices'):self.assertNotIn(key,options)
        self.assertIn('size=16m',options['tmpfs']['/workspace'])

    def test_template_drift_is_rejected_without_allocation(self):
        for key,value in [('purpose','agent'),('cpu',2),('image_digest','sha256:other'),('network_policy','public')]:
            with self.assertRaises(ValueError):self.adapter.create(self.row|{'template':PROFILE|{key:value}})
        self.client.images.get.assert_not_called()

    def test_completed_execution_uses_detached_argv_then_removes_whole_container(self):
        self.create();c=self.client.containers.current
        result=self.adapter.execute(self.row,'print(6*7)')
        self.assertEqual(result,{'status':'completed','exit_code':0,'text':'42\n','truncated':False})
        command=self.client.api.exec_create.call_args.args[1]
        self.assertEqual(base64.b64decode(command[-1]),b'print(6*7)')
        self.assertEqual(command[:4],['python3','-I','-B','-c'])
        self.client.api.exec_start.assert_called_once_with('job',detach=True)
        c.remove.assert_called_once_with(force=True)
        self.assertIsNone(self.client.containers.current)
        with self.assertRaises(ValueError):self.adapter.execute(self.row,'print(1)')

    def test_timeout_removes_environment_and_does_not_attempt_output_read(self):
        self.create();c=self.client.containers.current
        self.client.api.exec_inspect.return_value={'Running':True}
        with patch('provider.code_adapter.time.monotonic',side_effect=[0,11]):r=self.adapter.execute(self.row,'while True: pass')
        self.assertEqual(r['status'],'timeout');c.exec_run.assert_not_called();c.remove.assert_called_once_with(force=True)

    def test_cancel_during_poll_cleans_whole_environment_and_propagates(self):
        self.create();c=self.client.containers.current
        check=Mock(side_effect=[None,InterruptedError('cancel')])
        with self.assertRaises(InterruptedError):self.adapter.execute(self.row,'print(1)',check=check)
        c.remove.assert_called_once_with(force=True)

    def test_unknown_exec_submission_is_not_reissued_even_if_instance_still_exists(self):
        self.create();self.client.api.exec_create.side_effect=TimeoutError('unknown')
        self.client.containers.current.remove.side_effect=docker.errors.APIError('cleanup failed')
        with self.assertRaises(docker.errors.APIError):self.adapter.execute(self.row,'print(1)')
        restarted=CodeAdapter(self.tmp.name,self.client)
        with self.assertRaises(FileExistsError):restarted.execute(self.row,'print(2)')
        self.assertEqual(self.client.api.exec_create.call_count,1)
        self.client.containers.current.remove.side_effect=lambda **kw:setattr(self.client.containers,'current',None)
        self.assertTrue(restarted.reconcile_and_destroy(self.row)['creation_settled'])

    def test_foreign_labels_and_backend_id_cannot_be_executed_or_destroyed(self):
        self.create();c=self.client.containers.current
        for row in [self.row|{'execution_id':'foreign'},self.row|{'backend_instance_id':'foreign'},self.row|{'id':'foreign'}]:
            with self.assertRaises(ValueError):self.adapter.execute(row,'print(1)')
            with self.assertRaises(ValueError):self.adapter.reconcile_and_destroy(row)
        c.labels[LABEL]='foreign'
        with self.assertRaises(ValueError):self.adapter.reconcile_and_destroy(self.row)
        c.remove.assert_not_called();self.client.api.exec_create.assert_not_called()

    def test_unknown_absence_or_busy_lock_does_not_settle_creation(self):
        self.assertEqual(self.adapter.reconcile_and_destroy(self.row),{'absent':True,'creation_settled':False})
        with self.adapter.operation_lock(self.row):self.assertEqual(self.adapter.reconcile_and_destroy(self.row),{'absent':False,'creation_settled':False})

    def test_invalid_source_and_timeout_never_submit_or_destroy(self):
        self.create();c=self.client.containers.current
        for source in [None,'','  ','\x00','汉'*2731,True]:
            with self.assertRaises(ValueError):self.adapter.execute(self.row,source)
        for timeout in [True,0,11,1.5]:
            with self.assertRaises(ValueError):self.adapter.execute(self.row,'print(1)',timeout_seconds=timeout)
        self.client.api.exec_create.assert_not_called();c.remove.assert_not_called()
        self.assertEqual(len(base64.b64decode(validate_source('a'*8192))),8192)

    def test_malformed_or_oversized_output_is_rejected_and_cleaned(self):
        for data in [b'x'*6001,b'{}',b'{"data":"!","truncated":false}',json.dumps({'data':base64.b64encode(b'x'*4097).decode(),'truncated':False}).encode()]:
            with self.subTest(length=len(data)):
                # Separate lease root preserves the one-shot invariant across cases.
                with tempfile.TemporaryDirectory() as root:
                    adapter=CodeAdapter(root,self.client);row=self.row|adapter.create(self.row)
                    c=self.client.containers.current;c.exec_run.return_value=Mock(exit_code=0,output=data)
                    with self.assertRaises(ValueError):adapter.execute(row,'print(1)')
                    self.assertIsNone(self.client.containers.current)

    def test_truncated_utf8_output_remains_bounded_and_marks_truncation(self):
        self.create();c=self.client.containers.current
        c.exec_run.return_value=Mock(exit_code=0,output=json.dumps({'data':base64.b64encode(b'x'*4095+b'\xff').decode(),'truncated':True}).encode())
        result=self.adapter.execute(self.row,'print(1)')
        self.assertTrue(result['truncated']);self.assertTrue(result['text'].endswith('\ufffd'))

    def test_cleanup_api_error_only_succeeds_if_original_instance_is_absent(self):
        self.create();c=self.client.containers.current
        def removed(**kwargs):
            self.client.containers.current=None
            raise docker.errors.APIError('daemon500')
        c.remove.side_effect=removed
        self.assertEqual(self.adapter.execute(self.row,'print(1)')['status'],'completed')
        self.assertTrue(self.adapter.reconcile_and_destroy(self.row)['creation_settled'])

    def test_pinned_guest_programs_compile_and_digest_is_reproducible(self):
        compile(RUN,'<code-run>','exec');compile(READ,'<code-read>','exec')
        self.assertEqual(self.adapter.implementation_sha256,CodeAdapter(self.tmp.name,self.client).implementation_sha256)
        with patch('provider.code_adapter.RUN',RUN+'\n# drift'):
            altered=self.adapter.implementation_sha256
        self.assertNotEqual(altered,self.adapter.implementation_sha256)
