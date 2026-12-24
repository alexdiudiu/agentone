"""Container pool entry lifecycle, per-runner identity, and token checks."""

import json
import os
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

from agentone import config, container_pool, pool_runner

DSN = os.environ.get("LEDGER_DSN")


class PoolRunnerEnvTests(unittest.TestCase):
    def test_task_env_whitelists_and_never_leaks_manager_secrets(self):
        with mock.patch.dict(os.environ, {
                "AGENTONE_POOL_TOKEN": "manager-secret",
                "AGENTONE_API_URL": "http://api",
                "POD_NAME": "pool-pod",
                "PATH": "/bin", "HOME": "/tmp", "CUSTOM": "x"}):
            env = pool_runner.task_env({"AGENTONE_DATA_TOKEN": "task-token"})
        for leaked in ("AGENTONE_POOL_TOKEN", "AGENTONE_API_URL", "POD_NAME",
                       "CUSTOM", "AGENTONE_POOL_IDENTITY_FILE"):
            self.assertNotIn(leaked, env)
        self.assertEqual(env["PATH"], "/bin")
        self.assertEqual(env["AGENTONE_DATA_TOKEN"], "task-token")

    def test_runner_identity_file_round_trip_is_private(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "private", "identity.json")
            with mock.patch.object(pool_runner, "POD", "pool-pod-a"), \
                    mock.patch.object(pool_runner, "IDENTITY_FILE", path), \
                    mock.patch.object(pool_runner, "RUNNER_TOKEN", None), \
                    mock.patch.object(pool_runner, "RUNNER_ID", None):
                pool_runner._save_identity("runner-secret-value", "runner-id-1")
                self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
                self.assertTrue(pool_runner._load_identity())
                self.assertEqual(pool_runner.RUNNER_TOKEN, "runner-secret-value")
                self.assertEqual(pool_runner.RUNNER_ID, "runner-id-1")
                with mock.patch.object(pool_runner, "POD", "pool-pod-b"):
                    pool_runner.RUNNER_TOKEN = None
                    self.assertFalse(pool_runner._load_identity())
                with mock.patch.object(pool_runner, "POD", "pool-pod-a"):
                    pool_runner.RUNNER_TOKEN = "runner-secret-value"
                    pool_runner._clear_identity()
                    self.assertIsNone(pool_runner.RUNNER_TOKEN)
                    self.assertFalse(os.path.exists(path))


class PoolTokenTests(unittest.TestCase):
    def test_token_and_enable_flags(self):
        with mock.patch.object(config, "CONTAINER_POOL_TOKEN", "secret"), \
                mock.patch.object(config, "CONTAINER_POOL_TARGET", 1):
            self.assertTrue(container_pool.enabled())
            self.assertTrue(container_pool.authorize("secret"))
            self.assertTrue(container_pool.matches_shared_token("secret"))
            self.assertFalse(container_pool.matches_shared_token("other"))
            with self.assertRaises(container_pool.PoolError):
                container_pool.authorize("other")
            with self.assertRaises(container_pool.PoolError):
                container_pool.authorize("")
        with mock.patch.object(config, "CONTAINER_POOL_TOKEN", ""), \
                mock.patch.object(config, "CONTAINER_POOL_TARGET", 0):
            self.assertFalse(container_pool.enabled())
            self.assertFalse(container_pool.matches_shared_token("x"))
            with self.assertRaises(container_pool.PoolError):
                container_pool.authorize("x")


@unittest.skipUnless(DSN, "LEDGER_DSN not set; skipping container pool PostgreSQL tests")
class ContainerPoolPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from provider import task_ledger as L
        from agentone.store import PlatformStore
        from agentone.product import ProductStore
        cls.L = L
        cls.db = L.Ledger(DSN)
        L.ensure_test_database(cls.db.current_database())
        cls.db.init_schema(reset=True)
        PlatformStore(cls.db).init()
        ProductStore(cls.db).init()
        cls.pool = container_pool.ContainerPool(cls.db)
        cls.pool.init()

    def setUp(self):
        with self.db._tx() as con:
            con.run("DELETE FROM container_pool_entries")
            con.run("INSERT INTO platform_users(id,username,token_hash,role) "
                    "VALUES('u1','u1','h1','user') ON CONFLICT (id) DO NOTHING")

    def _job(self, agent_id="agent-1"):
        payload = {"kind": "agent_turn", "agent_id": agent_id,
                   "runtime_kind": "container",
                   "turn_id": "turn-" + agent_id}
        job_id = self.db.enqueue("agent_turn", payload, tenant="u1")
        claimed = self.db.claim("w1", lease_seconds=60, job_id=job_id)
        self.db.start(job_id, "w1", claimed["fence_token"])
        return job_id, claimed["fence_token"]

    def _register(self, pod_name, pod_ip=""):
        result = self.pool.register(pod_name, pod_ip)
        self.assertEqual(result["pod"], pod_name)
        self.assertEqual(result["state"], "READY")
        self.assertTrue(result["runner_id"])
        self.assertTrue(result["runner_token"])
        return result

    def test_register_assign_deliver_and_done(self):
        reg = self._register("pool-pod-1", "10.0.0.1")
        token = reg["runner_token"]
        self.assertEqual(self.pool.ready_count(), 1)
        job_id, fence = self._job()
        assigned = self.pool.assign(job_id, "w1", fence)
        self.assertEqual(assigned["pod"], "pool-pod-1")
        self.assertEqual(self.pool.ready_count(), 0)
        self.assertIsNone(self.pool.assign(job_id, "w1", fence))
        first = self.pool.assignment("pool-pod-1", token)
        self.assertEqual(first["job_id"], job_id)
        self.pool.done("pool-pod-1", job_id, token)
        self.assertEqual(self.pool.ready_count(), 1)
        self.assertIsNone(self.pool.assignment("pool-pod-1", token))
        with self.db._tx() as con:
            ref = con.run("SELECT runtime_ref FROM ledger_jobs WHERE id=:j",
                          j=job_id)[0][0]
        self.assertEqual(ref, "pool-pod-1")

    def test_done_requires_matching_claim_and_expiry_retires(self):
        reg = self._register("pool-pod-2")
        token = reg["runner_token"]
        job_id, fence = self._job()
        self.pool.assign(job_id, "w1", fence)
        with self.assertRaises(container_pool.PoolError):
            self.pool.done("pool-pod-2", "other-job", token)
        self.pool.done("pool-pod-2", job_id, token)
        with self.db._tx() as con:
            con.run("""UPDATE container_pool_entries
                          SET expires_at=now()-interval '1 minute'
                        WHERE pod_name='pool-pod-2'""")
        self.assertEqual(self.pool.expire(), 1)
        self.assertEqual(self.pool.ready_count(), 0)
        self.assertTrue(self.pool.assignment("pool-pod-2", token)["retire"])

    def test_claimed_credential_lookup_requires_matching_claimed_job(self):
        reg = self._register("pool-pod-4")
        token = reg["runner_token"]
        job_id, fence = self._job()
        self.assertFalse(self.pool.claimed("pool-pod-4", job_id))
        self.pool.assign(job_id, "w1", fence)
        self.assertTrue(self.pool.claimed("pool-pod-4", job_id))
        state = self.pool.pod_state("pool-pod-4")
        self.assertEqual((state["state"], state["job_id"], state["fresh"]),
                         ("CLAIMED", job_id, True))
        with self.db._tx(privileged=True) as con:
            con.run("""UPDATE container_pool_entries
                          SET updated_at=now()-interval '2 minutes'
                        WHERE pod_name='pool-pod-4'""")
        self.assertFalse(self.pool.pod_state("pool-pod-4")["fresh"])
        self.pool.touch("pool-pod-4", job_id, runner_token=token)
        self.assertTrue(self.pool.pod_state("pool-pod-4")["fresh"])
        self.assertFalse(self.pool.claimed("pool-pod-4", "other-job"))
        self.assertFalse(self.pool.claimed("pool-other", job_id))
        self.pool.done("pool-pod-4", job_id, token)
        self.assertFalse(self.pool.claimed("pool-pod-4", job_id))

    def test_register_rejects_claimed_pod(self):
        reg = self._register("pool-pod-3")
        token = reg["runner_token"]
        job_id, fence = self._job()
        self.pool.assign(job_id, "w1", fence)
        # The bootstrap shared-token path can never overwrite the identity.
        with self.assertRaises(container_pool.PoolDenied):
            self.pool.register("pool-pod-3")
        # The owning runner is told the pod is already claimed (409 at HTTP).
        with self.assertRaises(container_pool.PoolError):
            self.pool.register("pool-pod-3", runner_token=token)
        with self.assertRaises(container_pool.PoolDenied):
            self.pool.register("pool-pod-3", runner_token="wrong-token")
        # Re-registration after done keeps the same runner identity.
        self.pool.done("pool-pod-3", job_id, token)
        refreshed = self.pool.register("pool-pod-3", runner_token=token)
        self.assertEqual(refreshed["runner_id"], reg["runner_id"])
        self.assertNotIn("runner_token", refreshed)

    def test_register_and_assign_share_profile_contract(self):
        """v64.4 F06: a pod registered with profile 'large' is claimed only by
        an assign matching the profile; the default pool is unaffected."""
        self._register("pool-large-1", "10.0.0.5")
        with self.db._tx() as con:
            con.run("UPDATE container_pool_entries SET profile='large' "
                    "WHERE pod_name='pool-large-1'")
        self.assertEqual(self.pool.ready_count(profile="large"), 1)
        self.assertEqual(self.pool.ready_count(), 0)
        job, fence = self._job()
        assigned = self.pool.assign(job, "w1", fence, profile="large")
        self.assertEqual(assigned["pod"], "pool-large-1")
        self._register("pool-default-1", "10.0.0.6")
        job2, fence2 = self._job("agent-2")
        assigned2 = self.pool.assign(job2, "w1", fence2, profile="default")
        self.assertEqual(assigned2["pod"], "pool-default-1")
        job3, fence3 = self._job("agent-3")
        self.assertIsNone(self.pool.assign(job3, "w1", fence3, profile="default"))

    def test_two_runners_are_bound_to_their_own_entries(self):
        reg_a = self._register("pool-pod-a")
        token_a = reg_a["runner_token"]
        job_a, fence_a = self._job("agent-a")
        assigned_a = self.pool.assign(job_a, "w1", fence_a)
        self.assertEqual(assigned_a["pod"], "pool-pod-a")
        reg_b = self._register("pool-pod-b")
        token_b = reg_b["runner_token"]
        self.assertNotEqual(token_a, token_b)
        self.assertNotEqual(reg_a["runner_id"], reg_b["runner_id"])
        job_b, fence_b = self._job("agent-b")
        assigned_b = self.pool.assign(job_b, "w1", fence_b)
        self.assertEqual(assigned_b["pod"], "pool-pod-b")

        # The plaintext runner tokens are never stored in the pool table.
        with self.db._tx() as con:
            rows = con.run("""SELECT pod_name,runner_token_hash FROM container_pool_entries
                               ORDER BY pod_name""")
        self.assertEqual(len(rows), 2)
        for _, stored in rows:
            self.assertEqual(len(stored), 64)
            self.assertNotIn(stored, (token_a, token_b))

        # Runner A cannot read B's assignment, B's credential or change B's entry.
        with self.assertRaises(container_pool.PoolDenied):
            self.pool.assignment("pool-pod-b", token_a)
        with self.assertRaises(container_pool.PoolDenied):
            self.pool.assignment("pool-pod-b", "not-a-runner")
        with self.assertRaises(container_pool.PoolDenied):
            self.pool.touch("pool-pod-b", job_b, runner_token=token_a)
        with self.assertRaises(container_pool.PoolDenied):
            self.pool.done("pool-pod-b", job_b, token_a)
        with self.assertRaises(container_pool.PoolDenied):
            self.pool.done("pool-pod-b", job_b, "not-a-runner")
        with self.assertRaises(container_pool.PoolDenied):
            self.pool.register("pool-pod-b", runner_token=token_a)
        state = self.pool.pod_state("pool-pod-b")
        self.assertEqual((state["state"], state["job_id"]), ("CLAIMED", job_b))
        self.assertEqual(self.pool.authenticate_runner(token_b)["job_id"], job_b)

        # Both runners can still complete their own assignment.
        self.assertEqual(self.pool.assignment("pool-pod-a", token_a)["job_id"], job_a)
        self.assertEqual(self.pool.assignment("pool-pod-b", token_b)["job_id"], job_b)
        self.pool.done("pool-pod-a", job_a, token_a)
        self.pool.done("pool-pod-b", job_b, token_b)
        with self.db._tx() as con:
            rows = dict(con.run(
                """SELECT pod_name,state FROM container_pool_entries"""))
            refs = dict(con.run(
                """SELECT id,runtime_ref FROM ledger_jobs WHERE id IN (:a,:b)""",
                a=job_a, b=job_b))
        self.assertEqual(rows, {"pool-pod-a": "READY", "pool-pod-b": "READY"})
        self.assertEqual(refs, {job_a: "pool-pod-a", job_b: "pool-pod-b"})

    def test_http_pool_endpoints_isolate_two_runners(self):
        from agentone.api import Handler
        from agentone import workload_token

        class Store:
            @staticmethod
            def user_by_token(token):
                return None

        missing = object()
        old = (getattr(Handler, "ledger", missing),
               getattr(Handler, "pool", missing),
               getattr(Handler, "store", missing))
        Handler.ledger = self.db
        Handler.pool = self.pool
        Handler.store = Store()
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = "http://127.0.0.1:%d" % server.server_address[1]

        def call(method, path, body=None, token=None):
            data = None if body is None else json.dumps(body).encode()
            headers = {"Content-Type": "application/json"}
            if token:
                headers["Authorization"] = "Bearer " + token
            req = urllib.request.Request(base + path, data=data,
                                         method=method, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=15) as response:
                    raw = response.read()
                    return response.status, json.loads(raw) if raw else {}
            except urllib.error.HTTPError as exc:
                raw = exc.read()
                try:
                    return exc.code, json.loads(raw) if raw else {}
                except ValueError:
                    return exc.code, {}

        shared = "shared-pool-token-for-test"
        with mock.patch.object(config, "CONTAINER_POOL_TOKEN", shared), \
                mock.patch.object(config, "WORKLOAD_KEY", "test-key"), \
                mock.patch.object(config, "WORKLOAD_TOKEN_TTL", 900), \
                mock.patch.object(config, "DATA_API_URL", "http://api.test"), \
                mock.patch.object(config, "TASK_TIMEOUT_SECONDS", 60):
            try:
                # Two runners bootstrap with the shared token; A is assigned first.
                st, reg_a = call("POST", "/api/runtime/pool/register",
                                 {"pod_name": "pool-http-a", "pod_ip": "",
                                  "profile": "default"}, token=shared)
                self.assertEqual(st, 200)
                token_a = reg_a["runner_token"]
                job_a, fence_a = self._job("agent-http-a")
                self.assertEqual(self.pool.assign(job_a, "w1", fence_a)["pod"],
                                 "pool-http-a")
                st, reg_b = call("POST", "/api/runtime/pool/register",
                                 {"pod_name": "pool-http-b", "pod_ip": "",
                                  "profile": "default"}, token=shared)
                self.assertEqual(st, 200)
                token_b = reg_b["runner_token"]
                job_b, fence_b = self._job("agent-http-b")
                self.assertEqual(self.pool.assign(job_b, "w1", fence_b)["pod"],
                                 "pool-http-b")
                self.assertNotEqual(token_a, token_b)

                # Positive: both runners read their own assignment and credential.
                st, body_a = call("GET", "/api/runtime/pool/assignment",
                                  token=token_a)
                self.assertEqual((st, body_a["job_id"]), (200, job_a))
                st, body_b = call("GET", "/api/runtime/pool/assignment?pod=pool-http-b",
                                  token=token_b)
                self.assertEqual((st, body_b["job_id"]), (200, job_b))
                for body, job_id, agent_id, fence in (
                        (body_a, job_a, "agent-http-a", fence_a),
                        (body_b, job_b, "agent-http-b", fence_b)):
                    claims = workload_token.verify(
                        "test-key", body["env"]["AGENTONE_DATA_TOKEN"])
                    self.assertEqual((claims["j"], claims["a"], claims["fence"]),
                                     (job_id, agent_id, str(fence)))

                with self.db._tx() as con:
                    before_b = con.run(
                        """SELECT state,job_id,updated_at,runner_token_hash
                             FROM container_pool_entries
                            WHERE pod_name='pool-http-b'""")[0]
                # Negative: shared token and pod/job fields alone grant nothing.
                for path, token in (
                        ("/api/runtime/pool/assignment", shared),
                        ("/api/runtime/pool/assignment?pod=pool-http-b", shared),
                        ("/api/runtime/pool/assignment?pod=pool-http-b", token_a),
                        ("/api/runtime/pool/credential?pod=pool-http-b&job=" + job_b, shared),
                        ("/api/runtime/pool/credential?pod=pool-http-b&job=" + job_b, token_a),
                        ("/api/runtime/pool/credential?pod=pool-http-a&job=" + job_b, token_a),
                        ("/api/runtime/pool/credential?job=" + job_b, token_a)):
                    code, body = call("GET", path, token=token)
                    self.assertEqual(code, 403, (path, code))
                    self.assertNotIn(token_a, json.dumps(body))
                    self.assertNotIn(token_b, json.dumps(body))
                for body, token in (
                        ({"pod_name": "pool-http-b", "job_id": job_b}, shared),
                        ({"pod_name": "pool-http-b", "job_id": job_b}, token_a),
                        ({"pod_name": "pool-http-a", "job_id": job_b}, token_a),
                        ({"pod_name": "pool-http-b", "job_id": job_a}, token_b)):
                    code, payload = call("POST", "/api/runtime/pool/done",
                                         body, token=token)
                    self.assertEqual(code, 403, (body, code))
                    self.assertNotIn(token_a, json.dumps(payload))
                    self.assertNotIn(token_b, json.dumps(payload))
                for body, token in (
                        ({"pod_name": "pool-http-b"}, shared),
                        ({"pod_name": "pool-http-b"}, token_a),
                        ({"pod_name": "pool-http-a"}, token_b)):
                    code, payload = call("POST", "/api/runtime/pool/register",
                                         body, token=token)
                    self.assertEqual(code, 403)
                    self.assertNotIn(token_a, json.dumps(payload))
                    self.assertNotIn(token_b, json.dumps(payload))

                # Rejections did not alter B's assignment, heartbeat timestamp,
                # runner identity or ledger ownership.
                with self.db._tx() as con:
                    after_denied = con.run(
                        """SELECT state,job_id,updated_at,runner_token_hash
                             FROM container_pool_entries
                            WHERE pod_name='pool-http-b'""")[0]
                self.assertEqual(after_denied, before_b)
                code, cred_b = call(
                    "GET", "/api/runtime/pool/credential?pod=pool-http-b&job=" + job_b,
                    token=token_b)
                self.assertEqual(code, 200)
                self.assertEqual(cred_b["job_id"], job_b)
                claims = workload_token.verify("test-key", cred_b["token"])
                self.assertEqual((claims["j"], claims["fence"]),
                                 (job_b, str(fence_b)))
                code, again_b = call("GET", "/api/runtime/pool/assignment",
                                     token=token_b)
                self.assertEqual((code, again_b["job_id"]), (200, job_b))
                state_b = self.pool.pod_state("pool-http-b")
                self.assertEqual((state_b["state"], state_b["job_id"]),
                                 ("CLAIMED", job_b))
                self.assertEqual(self.db.get(job_b)["runtime_ref"], "pool-http-b")

                # Both runners can finish their own assignments.
                for token, pod, job_id in ((token_a, "pool-http-a", job_a),
                                           (token_b, "pool-http-b", job_b)):
                    code, result = call("POST", "/api/runtime/pool/done",
                                        {"pod_name": pod, "job_id": job_id},
                                        token=token)
                    self.assertEqual((code, result.get("state")), (200, "READY"))
                    code, refreshed = call(
                        "POST", "/api/runtime/pool/register",
                        {"pod_name": pod, "pod_ip": "", "profile": "default"},
                        token=token)
                    self.assertEqual(code, 200)
                    self.assertNotIn("runner_token", refreshed)
                with self.db._tx() as con:
                    states = dict(con.run(
                        "SELECT pod_name,state FROM container_pool_entries"))
                    refs = dict(con.run(
                        "SELECT id,runtime_ref FROM ledger_jobs WHERE id IN (:a,:b)",
                        a=job_a, b=job_b))
                self.assertEqual(states, {"pool-http-a": "READY",
                                          "pool-http-b": "READY"})
                self.assertEqual(refs, {job_a: "pool-http-a",
                                        job_b: "pool-http-b"})
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)
                for name, value in (("ledger", old[0]), ("pool", old[1]),
                                    ("store", old[2])):
                    if value is missing:
                        if hasattr(Handler, name):
                            delattr(Handler, name)
                    else:
                        setattr(Handler, name, value)


if __name__ == "__main__":
    unittest.main()
