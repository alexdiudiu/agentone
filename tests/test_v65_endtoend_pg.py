"""v65 phase 2: end-to-end two-tenant isolation over product resources.

Runs on an independent *_test database and uses the product layer directly
(no HTTP traffic, no preview resources).  Two tenants each walk the
"agent -> version -> publish -> deploy -> session -> turn -> file" path, then
we assert cross-tenant reads/writes are refused by RLS and that each tenant
never sees the other's entities.

This complements the unit-level RLS checks in test_v65_multitenant_pg.py by
proving the real product resource tables are tenant-scoped end to end.
"""
import os
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor


from provider.task_ledger import Ledger, ensure_test_database, tenant_context
from agentone.store import PlatformStore, token_hash
from agentone.product import ProductStore, ProductError

DSN = os.environ.get("LEDGER_DSN")


@unittest.skipUnless(DSN, "LEDGER_DSN not set; skipping v65 e2e tests")
class V65EndToEndIsolationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from agentone.capabilities import CapabilityStore
        cls.db = Ledger(DSN)
        ensure_test_database(cls.db.current_database())
        cls.db.init_schema(reset=True)
        cls.store = PlatformStore(cls.db)
        cls.store.init()
        cls.product = ProductStore(cls.db)
        cls.product.init()
        cls.caps = CapabilityStore(cls.db)
        cls.caps.init()

    def setUp(self):
        self.x = uuid.uuid4().hex[:6]
        self.u_a = self.store.create_user("a-" + self.x, token_hash("a-" + self.x), "user")
        self.u_b = self.store.create_user("b-" + self.x, token_hash("b-" + self.x), "user")
        self.t_a = self.store.create_tenant("et-a-" + self.x, self.u_a)
        self.t_b = self.store.create_tenant("et-b-" + self.x, self.u_b)
        self.store.add_tenant_member(self.t_a["id"], self.u_a, "admin")
        self.store.add_tenant_member(self.t_b["id"], self.u_b, "admin")

    def test_application_http_identity_and_atomic_request_limit(self):
        tenant = self.t_a["id"]
        with tenant_context(tenant):
            app = self.product.create_application(self.u_a, "HTTP client")
            cred = self.product.issue_application_credential(self.u_a, app["id"])
            agent = self.store.create_agent(self.u_a, "http-agent", "container", {})
            version = self.product.create_version(
                self.u_a, agent, "configured", "container", "test")
            publication = self.product.publish(self.u_a, agent, version["id"])
            dep = self.product.deploy(self.u_a, agent, publication["id"], "http-service")
            self.product.bind_application_deployment(self.u_a, app["id"], dep["id"])
            self.assertIsNotNone(self.product.application_by_token(cred["token"], dep["id"]))

        with tenant_context(self.t_b["id"]):
            self.assertIsNone(self.product.application_by_token(cred["token"], dep["id"]))
            identity = self.product.application_http_identity(cred["token"])
            self.assertEqual(identity["tenant_id"], tenant)
            self.assertEqual(identity["credential_id"], cred["id"])

        def take_request(_):
            with tenant_context(tenant):
                return self.product.reserve_application_http(app["id"], 3)

        with tenant_context(tenant), self.db._tx() as con:
            seconds_left = con.run(
                "SELECT 60-mod(extract(epoch FROM clock_timestamp()),60)")[0][0]
        if seconds_left < 3:
            import time
            time.sleep(float(seconds_left) + 0.1)
        with ThreadPoolExecutor(8) as pool:
            results = list(pool.map(take_request, range(8)))
        self.assertEqual(results.count(None), 3)
        self.assertTrue(all(1 <= retry <= 60 for retry in results if retry is not None))

        with tenant_context(tenant):
            self.assertTrue(self.product.revoke_application_credential(
                self.u_a, app["id"], cred["id"]))
            self.assertIsNone(self.product.application_by_token(cred["token"], dep["id"]))

    def test_model_connection_and_approvals_are_scoped_for_console(self):
        from agentone import config, model_gateway
        from agentone.governance import GovernanceStore

        with tenant_context(self.t_a["id"]):
            model = model_gateway.create(
                self.db, self.u_a, "console model", "openai",
                config.MODEL_LOCAL_ORIGIN, "fixture", None)
            agent = self.store.create_agent(self.u_a, "console-agent", "container", {})
            version = self.product.create_version(
                self.u_a, agent, "configured", "container", "fixture")
            publication = self.product.publish(self.u_a, agent, version["id"])
            dep = self.product.deploy(self.u_a, agent, publication["id"], "console service",
                                      model_connection_id=model["id"])
            with self.db._tx() as con:
                self.assertEqual(GovernanceStore(self.product)._service(
                    con, self.u_a, dep["id"])[0], agent)
            first = self.product.create_session(self.u_a, dep["id"], "first")
            other = self.product.create_session(self.u_a, dep["id"], "other")
            turn = self.product.create_turn(self.u_a, first["id"], "fixture")
            job = self.db.enqueue("agent_turn", tenant=self.u_a)
            self.product.attach_turn_job(turn["id"], job)
            approval = self.product.create_tool_approval(
                self.u_a, job, "loop", {"turn_id": turn["id"]})
            self.assertEqual(
                [row["id"] for row in self.product.list_tool_approvals(
                    self.u_a, session_id=first["id"])], [approval["id"]])
            self.assertEqual(self.product.list_tool_approvals(
                self.u_a, session_id=other["id"]), [])
        with tenant_context(self.t_b["id"]):
            self.assertEqual(model_gateway.list_connections(self.db, self.u_a), [])
            self.assertEqual(self.product.list_tool_approvals(
                self.u_a, session_id=first["id"]), [])

    def test_two_tenants_can_write_and_cannot_access_each_others_resources(self):
        resources = []
        for tenant, owner in ((self.t_a, self.u_a), (self.t_b, self.u_b)):
            with tenant_context(tenant["id"]):
                agent = self.store.create_agent(owner, "agent", "container", {})
                version = self.product.create_version(
                    owner, agent, "configured", "container", "test")
                publication = self.product.publish(owner, agent, version["id"])
                deployment = self.product.deploy(
                    owner, agent, publication["id"], "service", service_mode="session")
                project = self.product.create_project(owner, deployment["id"], "project")
                session = self.product.create_session(
                    owner, deployment["id"], "session", project_id=project["id"])
                turn = self.product.create_turn(owner, session["id"], "hello")
                self.product.commit_file(owner, session["id"], "hello.txt", b"hello")
                skill = self.caps.create_skill(owner, "skill", "test content")
                self.assertIn(skill["id"], {row["id"] for row in self.caps.list_skills(owner)})
                self.assertIsNotNone(self.product.get_turn(turn["id"]))
                self.assertEqual(self.product.file(owner, session["id"], "hello.txt")["bytes"], 5)
                job = self.db.enqueue("agent_turn", tenant=owner)
                self.product.attach_turn_job(turn["id"], job)
                execution = self.product.create_execution(turn, job, "container", version["id"])
                self.assertEqual(self.product.workspace_artifacts(owner, session["id"]), [])
                self.product.start_turn(turn["id"], job)
                key = owner + "/" + session["id"] + "/artifact/report.md"
                self.product.register_workspace_stage(owner, session["id"], key)
                source = self.product.get_turn(turn["id"])
                self.assertTrue(self.product.complete_turn(
                    source, [("report.md", b"output", key)], "done", {}, None))
                self.assertFalse(self.product.complete_turn(
                    source, [("late.md", b"late", key)], "late", {}, None))
                self.product.commit_file(owner, session["id"], "report.md", b"edited")
                artifact, = self.product.workspace_artifacts(owner, session["id"])
                self.assertEqual(artifact["execution_id"], execution)
                self.assertEqual(artifact["workspace_id"], session["id"])
                pinned = self.product.get_session(owner, session["id"])["service_revision_id"]
                self.assertEqual(artifact["service_revision_id"], pinned)
                self.assertTrue(artifact["service_revision_id"])
                self.assertEqual(artifact["file_version"], 1)
                self.assertEqual(artifact["object_key"], key)
                self.assertEqual(self.product.workspace_artifacts(
                    owner, session["id"], artifact["id"]), [artifact])
                self.assertEqual(self.product.list_project_files(owner, project["id"]), [])
                result = self.product.share_workspace_artifact(
                    owner, session["id"], artifact["id"], project["id"])
                self.assertEqual(self.product.share_workspace_artifact(
                    owner, session["id"], artifact["id"], project["id"]), result)
                self.assertEqual(self.product.get_project_file(
                    owner, project["id"], "report.md")["object_key"], key)
                with self.db._tx() as con:
                    con.run("UPDATE workspace_artifacts SET expires_at=now() WHERE id=:i",
                            i=artifact["id"])
                self.assertEqual(self.product.workspace_artifacts(owner, session["id"]), [])
                self.assertEqual(self.product.list_project_files(owner, project["id"]), [])
                self.assertEqual(self.product.collect_expired_workspace_artifacts(), 1)
                self.assertEqual(self.product.file_object_key(
                    owner, session["id"], "report.md", 1), key)
                worker = self.product.deploy(
                    owner, agent, publication["id"], "worker", service_mode="worker")
                task = self.product.create_session(
                    owner, worker["id"], "task", worker_workspace=True)
                self.assertTrue(self.product.get_session(owner, task["id"])["worker_workspace"])
                first = self.product.create_turn(owner, task["id"], "first")
                self.product.finish_turn(first["id"], "FAILED")
                with self.assertRaisesRegex(ProductError, "already has a task"):
                    self.product.create_turn(owner, task["id"], "second")
                resources.append((owner, deployment["id"], session["id"], turn["id"]))

        for tenant, (owner, deployment, session, turn) in zip(
                (self.t_b, self.t_a), resources):
            with tenant_context(tenant["id"]):
                self.assertIsNone(self.product.get_deployment(owner, deployment))
                self.assertIsNone(self.product.get_session(owner, session))
                self.assertIsNone(self.product.get_turn(turn))
                self.assertEqual(self.product.workspace_artifacts(owner, session), [])
                self.assertIsNone(self.product.file(owner, session, "hello.txt"))
                with self.assertRaises(ProductError):
                    self.product.commit_file(owner, session, "hello.txt", b"foreign")
                with self.db._tx() as con:
                    self.assertEqual(con.run(
                        "UPDATE session_files SET bytes=0 WHERE session_id=:s RETURNING name",
                        s=session), [])
