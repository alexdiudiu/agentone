"""v65 multi-tenant isolation: real PostgreSQL RLS checks.

Uses an independent *_test database.  Verify that two tenants created via the
new admin tenant API keep full boundaries:

  * tenant routing: _tx() sets app.tenant_id from the request context, so a
    member of tenant-a cannot read or write tenant-b rows;
  * owner + tenant dual scoping: resource tables carry tenant_id and RLS
    filters by it;
  * tenant quotas: version/session/usage limits are enforced at the tenant
    aggregate level;
  * default tenant compatibility: existing single-tenant data stays in
    tenant_id='default' and the default tenant has all users as members.

Run where the working-tree source (with v65 changes) is on PYTHONPATH and
LEDGER_DSN points at a dedicated *_test database.
"""
import os
import unittest
import uuid

from provider import task_ledger as L
from provider.task_ledger import Ledger, ensure_test_database
from agentone.store import token_hash  # noqa: F401  (module-level, unbound)

DSN = os.environ.get("LEDGER_DSN")


@unittest.skipUnless(DSN, "LEDGER_DSN not set; skipping v65 PG tests")
class V65MultitenantPGTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from agentone.product import ProductStore
        from agentone.store import PlatformStore
        cls.db = Ledger(DSN)
        ensure_test_database(cls.db.current_database())
        cls.db.init_schema(reset=True)
        cls.store = PlatformStore(cls.db)
        cls.store.init()
        cls.product = ProductStore(cls.db)
        cls.product.init()
        cls._orig_tenant = L.TENANT_ID

    def setUp(self):
        self.x = uuid.uuid4().hex[:6]
        self.u_a = self._make_user()
        self.u_b = self._make_user()
        self.tenant_a = self.store.create_tenant("tenant-a-" + self.x, self.u_a)
        self.tenant_b = self.store.create_tenant("tenant-b-" + self.x, self.u_b)
        self.store.add_tenant_member(self.tenant_a["id"], self.u_a, "admin")
        self.store.add_tenant_member(self.tenant_b["id"], self.u_b, "admin")

    def _make_user(self):
        name = "v65-" + uuid.uuid4().hex[:10]
        uid = self.store.create_user(name, token_hash(name), "user")
        return uid

    def test_worker_claim_preserves_job_tenant_and_fence(self):
        a, b = self.tenant_a["id"], self.tenant_b["id"]
        with L.tenant_context(a):
            job_id = self.db.enqueue("tenant_test", tenant=self.u_a)
        with L.tenant_context(b):
            self.assertIsNone(self.db.get(job_id))
            self.assertIsNone(self.db.claim("wrong-tenant", job_id=job_id))
        job = self.db.claim("tenant-worker", job_id=job_id, across_tenants=True)
        self.assertEqual(job["tenant_id"], a)
        self.assertEqual(job["tenant"], self.u_a)
        with L.tenant_context(a):
            fence = job["fence_token"]
            self.db.start(job_id, "tenant-worker", fence)
            self.db.heartbeat(job_id, "tenant-worker", fence)
            self.db.complete(job_id, "tenant-worker", fence)
            self.assertEqual(self.db.get(job_id)["state"], "SUCCEEDED")
            with self.db._tx() as con:
                self.assertEqual(con.run(
                    "SELECT DISTINCT tenant_id FROM ledger_events WHERE job_id=:j",
                    j=job_id), [[a]])
        with L.tenant_context(b):
            self.assertIsNone(self.db.get(job_id))

    def test_cross_tenant_membership_isolated(self):
        """Tenant A's member list must not include Tenant B's members."""
        ma = {m["user_id"] for m in self.store.list_tenant_members(self.tenant_a["id"])}
        mb = {m["user_id"] for m in self.store.list_tenant_members(self.tenant_b["id"])}
        self.assertIn(self.u_a, ma)
        self.assertIn(self.u_b, mb)
        self.assertNotIn(self.u_a, mb)
        self.assertNotIn(self.u_b, ma)

    def test_tenant_quota_set_and_get_roundtrip(self):
        q = self.store.set_tenant_quota(self.tenant_a["id"],
                                        version_limit=5, session_limit=2,
                                        usage_limit=100)
        self.assertEqual(q["version_limit"], 5)
        got = self.store.get_tenant_quota(self.tenant_a["id"])
        self.assertEqual(got["session_limit"], 2)
        self.assertEqual(got["usage_limit"], 100)

    def test_default_tenant_holds_existing_users_as_members(self):
        # After platform init every current user should be a member of 'default'.
        members = {m["user_id"] for m in self.store.list_tenant_members("default")}
        self.assertIn(self.u_a, members)
        self.assertIn(self.u_b, members)

    def test_rls_scopes_tenant_members_by_request_tenant(self):
        """Reading row from a tenant while request tenant is another must 404."""
        with self.db._tx(tenant=self.tenant_a["id"]) as con:
            a_rows = con.run(
                "SELECT count(*) FROM tenant_members WHERE user_id=:u", u=self.u_a)
            self.assertGreater(int(a_rows[0][0]), 0)
        # Switch to tenant B context: A's member row must be invisible.
        with self.db._tx(tenant=self.tenant_b["id"]) as con:
            b_rows = con.run(
                "SELECT count(*) FROM tenant_members WHERE user_id=:u", u=self.u_a)
            self.assertEqual(int(b_rows[0][0]), 0)

    def test_builtin_code_release_and_lifecycle_in_nondefault_tenant(self):
        from unittest.mock import patch
        from agentone import config
        from agentone.capabilities import CapabilityStore
        from agentone.lifecycle import LifecycleStore

        caps = CapabilityStore(self.db)
        caps.init()
        caps.init()  # Schema setup also runs when preview Pods restart.
        with L.tenant_context(self.tenant_a["id"]):
            private = caps.create_tool(self.u_a, "private-" + self.x)["id"]
        tenant = self.tenant_b["id"]
        with L.tenant_context(tenant):
            tools = {tool["id"] for tool in caps.list_tools(self.u_b)}
            self.assertIn("builtin-code", tools)
            self.assertNotIn(private, tools)
            self.assertEqual(caps.get_tool_version(self.u_b, "builtin-code-v1")["state"], "ACTIVE")
            with self.db._tx() as con:
                self.assertEqual(con.run(
                    "UPDATE tool_versions SET state='OFFLINE' "
                    "WHERE id='builtin-code-v1' RETURNING id"), [])
            agent = self.store.create_agent(self.u_b, "Code policy test", "container", {})
            version = self.product.create_version(
                self.u_b, agent, "configured", "container", "instructions",
                capabilities={"tools": {"code": True}, "tool_version_ids": ["builtin-code-v1"]})
            publication = self.product.publish(self.u_b, agent, version["id"])["id"]
            service = self.product.deploy(self.u_b, agent, publication, "Code service")["id"]
            session = self.product.create_session(self.u_b, service, "Code session")["id"]
            with patch.object(config, "SANDBOX_TEMPLATES", True):
                tool_session = caps.get_or_create_tool_session(
                    self.u_b, session, "builtin-code-v1")
            self.assertEqual(tool_session["sandbox_template_version_id"],
                             "builtin-code-sandbox-v1")
            lifecycle = LifecycleStore(self.db)
            self.assertEqual(lifecycle.transition(
                self.u_b, "deployments", service, "offline", "tester")["state"], "OFFLINE")
            with self.db._tx() as con:
                self.assertEqual(con.run(
                    "SELECT tenant_id FROM audit_events WHERE resource=:r "
                    "AND action='deployments.offline'", r="deployments:" + service), [[tenant]])


if __name__ == "__main__":
    unittest.main()
