import json
import tempfile
import unittest

from provider.cube import CubeAdapter, FINGERPRINT, SCOPE, TEMPLATE, UncertainCreate
from provider.db import Store
from provider.worker import Worker


class FakeCube(CubeAdapter):
    def __init__(self, root):
        super().__init__(root)
        self.instances, self.posts = {}, 0
        self.lose_response = False
        self.drift = False

    def request(self, method, path, body=None, missing_ok=False):
        if path.startswith("/templates/"):
            return {"status": "READY", "createRequest": {"annotations": {
                "cube.master.template.spec_fingerprint": "wrong" if self.drift else FINGERPRINT}},
                "replicas": [{"status": "READY", "spec": "cpu=2000m,mem=2000Mi"}]}
        if path == "/sandboxes":
            if method == "GET":
                return list(self.instances.values())
            self.posts += 1
            self.instances["sample"] = {"sandboxID": "sample", "metadata": body["metadata"],
                                        "templateID": TEMPLATE, "cpuCount": 2, "memoryMB": 2000}
            if self.lose_response:
                raise TimeoutError("controlled create response loss")
            return {"sandboxID": "sample"}
        sid = path.rsplit("/", 1)[1]
        if method == "DELETE":
            self.instances.pop(sid, None)
            return None
        return self.instances.get(sid)


class CubeCoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cube = FakeCube(self.tmp.name)
        self.lease = {"id": "lease-test", "execution_id": "execution-test", "provider": "microvm"}

    def tearDown(self):
        self.tmp.cleanup()

    def test_lost_response_reconciles_without_second_create(self):
        self.cube.lose_response = True
        with self.assertRaises(TimeoutError):
            self.cube.create(self.lease)
        self.assertEqual(self.cube.create(self.lease).id, "sample")
        self.assertEqual(self.cube.posts, 1)
        self.cube.destroy(self.lease)
        self.cube.destroy(self.lease)
        self.assertEqual(self.cube.instances, {})

    def test_uncertain_empty_create_holds_until_observed(self):
        self.cube.save_intent(self.lease, "pending")
        with self.assertRaises(UncertainCreate):
            self.cube.create(self.lease)
        with self.assertRaises(UncertainCreate):
            self.cube.destroy(self.lease)
        self.assertEqual(self.cube.posts, 0)

    def test_template_drift_fails_before_create_and_foreign_not_deleted(self):
        self.cube.drift = True
        with self.assertRaises(RuntimeError):
            self.cube.create(self.lease)
        self.assertEqual(self.cube.posts, 0)
        self.cube.instances["foreign"] = {"sandboxID": "foreign", "metadata": {
            "agentone.provider": SCOPE, "agentone.lease": "another-lease"}}
        self.cube.destroy(self.lease)
        self.assertIn("foreign", self.cube.instances)

    def test_resource_ledger_and_recovery_route_to_microvm(self):
        store = Store(self.tmp.name)
        store.init()
        store.seed_users({"a": {"token": "x" * 40, "role": "user"}})
        eid = store.submit("a", {"runtime_kind": "microvm", "timeout_seconds": 30,
                                 "startup_delay_seconds": 0}, "microvm-key")
        _, lease = store.admit()
        actual = store.query("SELECT * FROM runtime_leases")[0]
        self.assertEqual((actual["provider"], actual["cpu"], actual["memory_mb"]), ("microvm", 2, 2000))
        self.cube.create(lease)

        class MustNotUse:
            def destroy(self, _):
                raise AssertionError("wrong backend")

        Worker(store, {"container": MustNotUse(), "microvm": self.cube}).recover()
        self.assertEqual(store.query("SELECT state FROM runtime_leases")[0]["state"], "RELEASED")
        self.assertEqual(self.cube.instances, {})
        self.assertEqual(json.loads(store.query("SELECT request_json FROM infra_executions")[0]["request_json"])["_plan"]["template_fingerprint"], FINGERPRINT)

    def test_microvm_backend_failure_does_not_fall_back_to_container(self):
        store = Store(self.tmp.name)
        store.init()
        store.seed_users({"a": {"token": "x" * 40, "role": "user"}})
        store.submit("a", {"runtime_kind": "microvm", "timeout_seconds": 30,
                           "startup_delay_seconds": 0}, "fail-closed")
        row, lease = store.admit()

        class Unavailable:
            def create(self, _):
                raise ConnectionError("controlled Cube connection failure")

            def destroy(self, _):
                pass

        class Forbidden:
            def create(self, _):
                raise AssertionError("must not route to container")

        worker = Worker(store, {"microvm": Unavailable(), "container": Forbidden()})
        with self.assertLogs("provider.worker", level="ERROR"):
            worker.run_one(row, lease)
        result = store.query("SELECT state,error FROM infra_executions")[0]
        self.assertEqual(result["state"], "FAILED")
        self.assertEqual(result["error"], "PROVIDER_ERROR:ConnectionError")


if __name__ == "__main__":
    unittest.main()
