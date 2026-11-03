import json
import tempfile
import unittest
from unittest.mock import Mock, patch

import docker

from provider.adapter import LABEL, SCOPE
from provider.browser_adapter import BrowserAdapter, IMAGE, PROFILE, sandbox_verified
from provider.browser_runtime import COMMAND, SERVICE


class Containers:
    def __init__(self):
        self.current=None
        self.options=None
        self.removes=0

    def get(self,name):
        if self.current is None:raise docker.errors.NotFound('missing')
        return self.current

    def create(self,image,**kwargs):
        self.options=kwargs
        self.current=Mock(id='browser-id',labels=kwargs['labels'],status='running')
        def execute(command):
            if command[-1]=='shutdown':self.current.status='exited'
            data={'ready':True} if command[-1]=='ready' else {'version_page':'--headless=new','sandbox_page':'Layer 1 Sandbox\tNamespace\nPID namespaces\tYes\nSeccomp-BPF sandbox\tYes'}
            return Mock(exit_code=0,output=json.dumps(data).encode())
        self.current.exec_run.side_effect=execute
        def remove(**kwargs):
            self.removes+=1
            self.current=None
        self.current.remove.side_effect=remove
        return self.current


class BrowserAdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.client=Mock()
        self.client.containers=Containers()
        self.adapter=BrowserAdapter(self.tmp.name,self.client)
        self.row={'id':'caplease-test','execution_id':'execution-test','instance_name':'aone-cap-test',
                  'purpose':'browser','runtime_kind':'container','template':dict(PROFILE)}

    def create(self):
        self.row.update(self.adapter.create(self.row))

    def test_fixed_image_nonroot_no_network_no_mounts_and_bounded_resources(self):
        self.create()
        self.client.images.get.assert_called_once_with(IMAGE)
        options=self.client.containers.options
        self.assertEqual(options['user'],'1200:1201')
        self.assertEqual(options['network_mode'],'none')
        self.assertTrue(options['read_only'])
        self.assertNotIn('volumes',options)
        self.assertNotIn('ports',options)
        self.assertEqual(options['cap_drop'],['ALL'])
        self.assertIn('no-new-privileges:true',options['security_opt'])
        self.assertIn('apparmor=agentone-browser-v1',options['security_opt'])
        self.assertEqual(json.loads(next(v[8:] for v in options['security_opt'] if v.startswith('seccomp=')))['defaultAction'],'SCMP_ACT_ERRNO')
        self.assertEqual(options['mem_limit'],'768m')
        self.assertEqual(options['pids_limit'],256)
        self.assertEqual(options['environment']['HOME'],'/tmp')

    def test_template_mismatch_rejected_before_creating(self):
        for field,value in [('image_digest','sha256:'+'a'*64),('network_policy','restricted'),('cpu',2),('purpose','agent')]:
            row=self.row|{'template':PROFILE|{field:value}}
            with self.assertRaises(ValueError):self.adapter.create(row)
        self.assertIsNone(self.client.containers.current)

    def test_existing_instance_is_not_implicitly_recreated(self):
        self.create()
        with self.assertRaises(ValueError):self.adapter.create(self.row)

    def test_wrong_lease_and_backend_identity_cannot_control_or_remove(self):
        self.create()
        for row in [self.row|{'id':'foreign'},self.row|{'backend_instance_id':'foreign'}]:
            with self.assertRaises(ValueError):self.adapter.reconcile_and_destroy(row)
        self.assertEqual(self.client.containers.removes,0)

    def test_foreign_provider_labels_are_rejected(self):
        self.create()
        self.client.containers.current.labels[LABEL]='foreign'
        with self.assertRaises(ValueError):self.adapter.owned(self.row)

    def test_unknown_absence_is_not_creation_settlement(self):
        self.assertEqual(self.adapter.reconcile_and_destroy(self.row),{'absent':True,'creation_settled':False})

    def test_cleanup_can_confirm_observed_instance_or_known_completed_create(self):
        self.create()
        self.assertEqual(self.adapter.reconcile_and_destroy(self.row),{'absent':True,'creation_settled':True})
        self.assertEqual(self.adapter.reconcile_and_destroy(self.row),{'absent':True,'creation_settled':True})

    def test_inflight_operation_lock_prevents_false_settlement(self):
        with self.adapter.operation_lock(self.row):
            self.assertEqual(self.adapter.reconcile_and_destroy(self.row),{'absent':False,'creation_settled':False})

    def test_arbitrary_url_script_or_command_is_never_dispatched(self):
        self.create()
        container=self.client.containers.current
        container.exec_run.reset_mock()
        for operation in ['http://example.com','file:///etc/passwd','execute_script','sh']:
            with self.assertRaises(ValueError):self.adapter.command(self.row,operation)
        container.exec_run.assert_not_called()

    def test_invalid_or_oversized_driver_output_rejected(self):
        self.create()
        self.client.containers.current.exec_run.side_effect=None
        self.client.containers.current.exec_run.return_value=Mock(exit_code=0,output=b'x'*16001)
        with self.assertRaises(ValueError):self.adapter.command(self.row,'inspect')

    def test_candidate_programs_are_valid_standalone_python(self):
        compile(SERVICE,'<browser-service>','exec')
        compile(COMMAND,'<browser-command>','exec')

    def test_sandbox_inspection_requires_namespace_and_seccomp_and_no_disable_flags(self):
        good={'version_page':'--headless','sandbox_page':'Layer 1 Sandbox\tNamespace\nPID namespaces\tYes\nSeccomp-BPF sandbox\tYes'}
        self.assertTrue(sandbox_verified(good))
        for candidate in [{},good|{'version_page':'--no-sandbox'},good|{'sandbox_page':good['sandbox_page'].replace('Seccomp-BPF sandbox\tYes','Seccomp-BPF sandbox\tNo')}]:
            self.assertFalse(sandbox_verified(candidate))

    def test_disabled_browser_sandbox_never_becomes_ready(self):
        original=self.client.containers.create
        def create(*args,**kwargs):
            container=original(*args,**kwargs)
            container.exec_run.side_effect=lambda command:Mock(exit_code=0,output=json.dumps({'ready':True} if command[-1]=='ready' else {'version_page':'--no-sandbox','sandbox_page':'Seccomp-BPF sandbox\tNo'}).encode())
            return container
        self.client.containers.create=create
        with self.assertRaises(ValueError):self.adapter.create(self.row)
        self.assertIsNotNone(self.client.containers.current)
        self.assertTrue(self.adapter.reconcile_and_destroy(self.row)['creation_settled'])

    def test_security_policy_drift_is_rejected_before_container_creation(self):
        with patch('provider.browser_adapter.SECCOMP_SHA256','invalid'):
            with self.assertRaises(ValueError):self.adapter.create(self.row)
        self.assertIsNone(self.client.containers.current)

    def test_graceful_shutdown_removes_exited_container_without_force(self):
        self.create();container=self.client.containers.current
        original=container.remove.side_effect
        def remove(**kwargs):
            self.assertFalse(kwargs['force']);return original(**kwargs)
        container.remove.side_effect=remove
        self.assertTrue(self.adapter.reconcile_and_destroy(self.row)['creation_settled'])

    def test_delete_500_is_only_success_when_original_instance_is_confirmed_absent(self):
        self.create();container=self.client.containers.current
        def removed_but_error(**kwargs):
            self.client.containers.current=None
            raise docker.errors.APIError('synthetic daemon error',response=Mock(status_code=500))
        container.remove.side_effect=removed_but_error
        self.assertEqual(self.adapter.reconcile_and_destroy(self.row),{'absent':True,'creation_settled':True})

    def test_delete_500_with_remaining_instance_cannot_release_reservation(self):
        self.create();container=self.client.containers.current
        container.remove.side_effect=docker.errors.APIError('synthetic daemon error',response=Mock(status_code=500))
        with self.assertRaises(docker.errors.APIError):self.adapter.reconcile_and_destroy(self.row)
        self.assertIs(self.client.containers.current,container)
