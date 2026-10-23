import json
import os
import tempfile
import unittest
import uuid

from provider.vm import VMAdapter


@unittest.skipUnless(os.environ.get("PROVIDER_VM_TESTS") == "1", "requires authorized local VM broker")
class VMBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.adapter = VMAdapter()
        identity = uuid.uuid4().hex
        self.lease = {"id": "vm-filetest-" + identity, "execution_id": "test-" + identity}
        self.instance = self.adapter.create(self.lease)

    def tearDown(self):
        try:
            self.adapter.destroy(self.lease)
        finally:
            self.tmp.cleanup()

    def test_binary_boundary_and_symlink_rejection(self):
        data = bytes(range(256)) * 100
        self.adapter.put_file(self.instance, "binary.dat", data)
        self.assertEqual(self.adapter.get_file(self.instance, "binary.dat"), data)
        for path in ("../etc/passwd", "/etc/passwd", "a//b"):
            with self.assertRaises(ValueError):
                self.adapter.get_file(self.instance, path)
        code = "import os; os.symlink('/etc/passwd','/workspace/link'); os.symlink('/etc','/workspace/parent'); open('/workspace/huge','wb').write(b'x'*600000)"
        self.assertEqual(self.instance.exec_run(["python3", "-c", code]).exit_code, 0)
        for path in ("link", "parent/passwd", "huge"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.adapter.get_file(self.instance, path)
        with self.assertRaises(ValueError):
            self.adapter.put_file(self.instance, "parent/passwd", b"overwrite")

    def test_foreign_lease_does_not_delete_and_destroy_is_idempotent(self):
        other = {"id": "foreign-lease", "execution_id": "foreign-execution"}
        self.adapter.destroy(other)
        self.assertTrue(any(x["domain"] == self.instance.id for x in self.adapter.list_managed()))
        with self.assertRaises(RuntimeError):
            self.adapter.destroy({**self.lease, "execution_id": "foreign-execution"})
        self.adapter.destroy(self.lease)
        self.adapter.destroy(self.lease)
        self.assertFalse(any(x["domain"] == self.instance.id for x in self.adapter.list_managed()))


if __name__ == "__main__":
    unittest.main()
