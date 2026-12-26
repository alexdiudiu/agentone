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

    def test_tenant_admin_role_is_not_a_platform_role(self):
        """v65: tenant administration stays inside the tenant."""
        import uuid
        suffix = uuid.uuid4().hex[:8]
        token = "tok-t-" + suffix
        uid = self.store.create_user("tm-tenant-admin-" + suffix, token, "user")
        self.store.set_tenant_member_role("default", uid, "admin")
        self.assertEqual(self.store.user_by_token(token)["role"], "user")
        members = {m["user_id"]: m for m in self.store.list_tenant_members("default")}
        self.assertEqual(members[uid]["role"], "admin")

    def test_user_in_new_tenant_binds_token_to_that_tenant(self):
        """A user created inside a tenant operates there, not in default."""
        import uuid
        suffix = uuid.uuid4().hex[:8]
        owner_token = "tok-owner-" + suffix
        owner = self.store.create_user("tm-owner-" + suffix, owner_token, "admin")
        tenant = self.store.create_tenant("租户-" + suffix, owner)
        token = "tok-new-" + suffix
        uid = self.store.create_user("tm-member-" + suffix, token, "user",
                                     tenant_id=tenant["id"],
                                     member_role="admin")
        bound = self.store.user_by_token(token)
        self.assertEqual(bound["tenant_id"], tenant["id"])
        members = {m["user_id"]: m for m in
                   self.store.list_tenant_members(tenant["id"])}
        self.assertEqual(members[uid]["role"], "admin")
        roles = {t["id"]: t["role"] for t in self.store.list_user_tenants(uid)}
        self.assertEqual(roles[tenant["id"]], "admin")
        with self.assertRaises(ValueError):
            self.store.create_user("tm-ghost-" + suffix, "tok-g-" + suffix,
                                   "user", tenant_id="tenant-missing")

    def test_invite_by_username_remove_and_last_admin_guard(self):
        import uuid
        suffix = uuid.uuid4().hex[:8]
        owner = self.store.create_user("tm-own-" + suffix,
                                       "tok-own-" + suffix, "admin")
        tenant = self.store.create_tenant("邀请租户-" + suffix, owner)
        invitee_name = "tm-invitee-" + suffix
        invitee = self.store.create_user(invitee_name,
                                         "tok-inv-" + suffix, "user")
        added = self.store.add_tenant_member(
            tenant["id"], role="admin", username=invitee_name,
            actor_user_id=owner)
        self.assertEqual(added["user_id"], invitee)
        self.assertEqual(
            self.store.get_tenant_member(tenant["id"], invitee)["role"],
            "admin")
        self.store.remove_tenant_member(tenant["id"], invitee)
        self.assertIsNone(self.store.get_tenant_member(tenant["id"], invitee))
        with self.assertRaises(ValueError):
            self.store.remove_tenant_member(tenant["id"], owner)

    def test_password_login_tenant_admin_and_password_reset(self):
        import uuid
        suffix = uuid.uuid4().hex[:8]
        username = "tm-pw-admin-" + suffix
        created = self.store.create_tenant_with_admin(
            "口令租户-" + suffix, username, "initial-pass-1")
        self.assertEqual(created["initial_admin"]["username"], username)
        self.assertNotIn("token", created["initial_admin"])
        session = self.store.authenticate(username, "initial-pass-1")
        self.assertIsNotNone(session)
        self.assertTrue(session["token"].startswith("aos_"))
        bound = self.store.user_by_token(session["token"])
        self.assertEqual(bound["username"], username)
        self.assertEqual(bound["tenant_id"], created["id"])
        membership = self.store.get_tenant_member(
            created["id"], created["initial_admin"]["id"])
        self.assertEqual(membership["role"], "admin")
        self.assertIsNone(self.store.authenticate(username, "wrong-pass-1"))
        self.store.set_password(created["initial_admin"]["id"], "new-pass-2")
        self.assertIsNone(self.store.user_by_token(session["token"]))
        self.assertIsNone(self.store.authenticate(username, "initial-pass-1"))
        self.assertIsNotNone(self.store.authenticate(username, "new-pass-2"))
        with self.assertRaises(ValueError):
            self.store.create_tenant_with_admin("重复-" + suffix, username, "initial-pass-1")

    def test_removed_home_tenant_falls_back_to_default(self):
        import uuid
        suffix = uuid.uuid4().hex[:8]
        owner = self.store.create_user("tm-own2-" + suffix,
                                       "tok-own2-" + suffix, "admin")
        tenant = self.store.create_tenant("退出租户-" + suffix, owner)
        token = "tok-leave-" + suffix
        uid = self.store.create_user("tm-leave-" + suffix, token, "user",
                                     tenant_id=tenant["id"], member_role="user")
        self.assertEqual(self.store.user_by_token(token)["tenant_id"],
                         tenant["id"])
        self.store.remove_tenant_member(tenant["id"], uid)
        bound = self.store.user_by_token(token)
        self.assertEqual(bound["tenant_id"], "default")
        self.assertIsNotNone(
            self.store.get_tenant_member("default", uid))


if __name__ == "__main__":
    unittest.main()
