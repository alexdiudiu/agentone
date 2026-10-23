"""仅在测试服务器带 Docker socket 的验证容器中执行。"""
import os
import uuid
import unittest

from provider.adapter import DockerAdapter, IMAGE


@unittest.skipUnless(os.environ.get("PROVIDER_DOCKER_TESTS") == "1", "requires authorized test Docker")
class DockerBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.adapter = DockerAdapter()
        identity = uuid.uuid4().hex
        self.lease = {"id": "filetest-" + identity, "execution_id": "filetest-" + identity,
                      "instance_name": "agentone-filetest-" + identity}
        self.container = self.adapter.create(self.lease)
        self.container.start()

    def tearDown(self):
        self.adapter.destroy(self.lease)

    def test_binary_roundtrip_and_path_rejection(self):
        data = bytes(range(256)) * 100
        self.adapter.put_file(self.container, "binary.dat", data)
        self.assertEqual(self.adapter.get_file(self.container, "binary.dat"), data)
        for path in ("../etc/passwd", "/etc/passwd", "./binary.dat"):
            with self.assertRaises(ValueError):
                self.adapter.get_file(self.container, path)
        with self.assertRaises(ValueError):
            self.adapter.put_file(self.container, "large.dat", b"x" * 40001)

    def test_symlink_parent_and_oversize_rejected(self):
        code = "import os; os.symlink('/etc/passwd','/workspace/link'); os.symlink('/etc','/workspace/parent'); open('/workspace/huge','wb').write(b'x'*600000)"
        self.assertEqual(self.container.exec_run(["python", "-c", code]).exit_code, 0)
        for path in ("link", "parent/passwd", "huge"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.adapter.get_file(self.container, path)
        for path in ("link", "parent/passwd"):
            with self.subTest(write=path), self.assertRaises(ValueError):
                self.adapter.put_file(self.container, path, b"overwrite")

    def test_byo_native_dependency_load_and_mount_boundaries(self):
        lease = {**self.lease, 'id':self.lease['id']+'byo', 'instance_name':self.lease['instance_name']+'byo', 'task_kind':'byo_agent'}
        instance = self.adapter.create(lease)
        try:
            instance.start()
            # A new interpreter must mmap the copied extension from the BYO tmpfs.
            prepare = "import _json,shutil;shutil.copyfile(_json.__file__,'/workspace/native.so')"
            self.assertEqual(instance.exec_run(['python','-I','-c',prepare]).exit_code,0)
            load = "import importlib.util; s=importlib.util.spec_from_file_location('_json','/workspace/native.so'); importlib.util.module_from_spec(s)"
            self.assertEqual(instance.exec_run(['python','-I','-c',load]).exit_code,0)
            evidence=self.adapter.evidence(instance)
            self.assertEqual(evidence['bind_mounts'],0)
            self.assertTrue(evidence['read_only'])
            self.assertIn('exec,size=128m',evidence['tmpfs']['/workspace'])
            self.assertIn('noexec',evidence['tmpfs']['/tmp'])
        finally:
            self.adapter.destroy(lease)

    def test_destroy_is_idempotent_and_ownership_enforced(self):
        foreign = {**self.lease, "id": "wrong-owner"}
        with self.assertRaises(RuntimeError):
            self.adapter.destroy(foreign)
        self.assertIsNotNone(self.adapter.owned(self.lease["instance_name"], self.lease["id"]))
        self.adapter.destroy(self.lease)
        self.adapter.destroy(self.lease)


if __name__ == "__main__":
    unittest.main()
