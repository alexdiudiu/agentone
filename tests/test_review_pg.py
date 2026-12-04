"""PostgreSQL regressions for review fixes (dedicated *_test DB only)."""
import os
import threading
import unittest
import uuid

from agentone.store import PlatformStore
from agentone.product import ProductStore

DSN = os.environ.get("LEDGER_DSN")


@unittest.skipUnless(DSN, "LEDGER_DSN not set; skipping review PostgreSQL tests")
class ReviewPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from provider import task_ledger as L
        cls.db = L.Ledger(DSN)
        L.ensure_test_database(cls.db.current_database())
        cls.db.init_schema(reset=True)
        cls.store = PlatformStore(cls.db)
        cls.store.init()
        ProductStore(cls.db).init()

    def test_two_admins_cannot_be_demoted_concurrently(self):
        suffix = uuid.uuid4().hex[:8]
        first = self.store.create_user("race-a-" + suffix, "tok-a-" + suffix,
                                       "admin")
        second = self.store.create_user("race-b-" + suffix, "tok-b-" + suffix,
                                        "admin")
        tenant = "default"
        with self.db._tx() as con:
            # The test database carries members from other suites; isolate the
            # admin-count race to exactly the two users created here.
            con.run("DELETE FROM tenant_members WHERE tenant_id=:t", t=tenant)
            for uid in (first, second):
                con.run("""INSERT INTO tenant_members(tenant_id,user_id,role)
                           VALUES(:t,:u,'admin')
                           ON CONFLICT (tenant_id,user_id) DO UPDATE SET role='admin'""",
                        t=tenant, u=uid)
        barrier = threading.Barrier(2)
        outcomes = []

        def demote(user_id, token):
            from provider import task_ledger as L
            db = L.Ledger(DSN)
            store = PlatformStore(db)
            barrier.wait()
            try:
                store.set_tenant_member_role(tenant, user_id, "user")
                outcomes.append("ok")
            except ValueError:
                outcomes.append("denied")

        threads = [threading.Thread(target=demote, args=(uid, tok))
                   for uid, tok in ((first, "tok-a-" + suffix),
                                    (second, "tok-b-" + suffix))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
        self.assertEqual(sorted(outcomes), ["denied", "ok"])
        members = {m["user_id"]: m["role"]
                   for m in self.store.list_tenant_members(tenant)}
        self.assertEqual(sum(1 for role in members.values()
                             if role == "admin"), 1)

    def test_application_tx_uses_non_superuser_role(self):
        with self.db._tx() as con:
            user = con.run("SELECT current_user")[0][0]
            superuser = con.run(
                """SELECT rolsuper OR rolbypassrls FROM pg_roles
                    WHERE rolname = current_user""")[0][0]
        self.assertEqual(user, os.environ.get("AGENTONE_DB_APP_ROLE",
                                              "agentone_app"))
        self.assertFalse(superuser)
