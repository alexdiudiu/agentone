"""Tenant membership and role administration (PostgreSQL)."""

import os
import unittest

from agentone.store import PlatformStore
from agentone.product import ProductStore

DSN = os.environ.get("LEDGER_DSN")


@unittest.skipUnless(DSN, "LEDGER_DSN not set; skipping tenant membership tests")
class TenantMemberTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from provider import task_ledger as L
        cls.db = L.Ledger(DSN)
        L.ensure_test_database(cls.db.current_database())
        cls.db.init_schema(reset=True)
        cls.store = PlatformStore(cls.db)
        cls.store.init()
        ProductStore(cls.db).init()

    def test_create_user_adds_member_and_role_rules(self):
        import uuid
        suffix = uuid.uuid4().hex[:8]
        first = self.store.create_user("tm-admin-" + suffix, "tok-a-" + suffix,
                                       "admin")
        second = self.store.create_user("tm-user-" + suffix, "tok-b-" + suffix,
                                        "user")
        members = {m["user_id"]: m for m in self.store.list_tenant_members()}
        self.assertIn(first, members)
        self.assertEqual(members[first]["role"], "admin")
        self.assertEqual(members[second]["role"], "user")
        with self.assertRaises(ValueError):
            self.store.set_tenant_member_role("default", first, "user")
        promoted = self.store.set_tenant_member_role("default", second, "admin")
        self.assertEqual(promoted["role"], "admin")
        self.assertEqual(self.store.set_tenant_member_role(
            "default", first, "user")["role"], "user")


if __name__ == "__main__":
    unittest.main()
