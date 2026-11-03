import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from provider.infra_configuration import LocalProbe, catalog, match_template
from vm_broker.manager import Manager
from provider.vm import BASE_NAME


class InfrastructureProbeTests(unittest.TestCase):
    def test_docker_probe_requires_fixed_image_and_closes_connection(self):
        adapter = MagicMock()
        adapter.list_managed.return_value = []
        with patch('provider.adapter.DockerAdapter', return_value=adapter):
            report = LocalProbe('/tmp')(['container'])
        self.assertTrue(report['container']['ok'])
        adapter.client.images.get.assert_called_once()
        adapter.client.close.assert_called_once()
        adapter.client.images.get.side_effect = RuntimeError('private credentials')
        with patch('provider.adapter.DockerAdapter', return_value=adapter):
            report = LocalProbe('/tmp')(['container'])
        self.assertEqual(report['container'], {'ok': False, 'error': 'PROBE_FAILED'})
        self.assertNotIn('private', str(report))

    def test_vm_probe_requires_new_broker_capabilities_and_exact_base(self):
        adapter = MagicMock()
        adapter.request.return_value = {'image_sha256': 'wrong'}
        with patch('provider.vm.VMAdapter', return_value=adapter):
            self.assertFalse(LocalProbe('/tmp')(['vm'])['vm']['ok'])
        from provider.vm import BASE_HASH
        adapter.request.return_value = {'image_sha256': BASE_HASH}
        adapter.list_managed.return_value = []
        with patch('provider.vm.VMAdapter', return_value=adapter):
            self.assertTrue(LocalProbe('/tmp')(['vm'])['vm']['ok'])

    def test_browser_purpose_cannot_masquerade_as_legacy_agent_profile(self):
        with self.assertRaises(ValueError):
            match_template(catalog()['profiles'][0] | {'purpose': 'browser'})

    def test_broker_capabilities_hashes_base_and_checks_libvirt_without_creating_vm(self):
        with tempfile.TemporaryDirectory() as root:
            manager = Manager(root)
            base = Path(root) / 'base'
            base.mkdir()
            (base / BASE_NAME).write_bytes(b'fixture-image')
            digest = hashlib.sha256(b'fixture-image').hexdigest()
            with patch('vm_broker.manager.BASE_HASH', digest), patch.object(manager, 'virsh', return_value='') as virsh:
                self.assertEqual(manager.capabilities(), {'image_sha256': digest})
                virsh.assert_called_once_with('list', '--all', '--name')
            with self.assertRaises(ValueError):
                manager.capabilities()
            self.assertEqual(list(manager.instances.iterdir()), [])


if __name__ == '__main__':
    unittest.main(verbosity=2)
