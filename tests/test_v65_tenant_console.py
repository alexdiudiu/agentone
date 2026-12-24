"""v65 tenant console API scope (local, no database).

Covers the permission boundary decided for the console: platform admins may
manage every tenant, tenant admins only the tenants where they hold an admin
membership, and ordinary members none.  The actual membership lookup is
database-backed; here it is mocked so the routing rule is pinned down.
"""
import os
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentone.api import Handler


class TenantConsoleScopeTests(unittest.TestCase):
    def handler(self):
        h = object.__new__(Handler)
        h._tenant_admin = Mock(return_value=False)
        return h

    def test_platform_admin_manages_every_tenant_without_membership(self):
        h = self.handler()
        user = {"id": "u-platform", "role": "admin"}
        self.assertTrue(h._can_manage_tenant(user, "tenant-any"))
        self.assertFalse(h._tenant_admin.called)

    def test_member_is_denied_without_admin_membership(self):
        h = self.handler()
        self.assertFalse(h._can_manage_tenant({"id": "u-member", "role": "user"},
                                              "tenant-a"))

    def test_tenant_admin_is_limited_to_the_checked_tenant(self):
        h = self.handler()
        h._tenant_admin.side_effect = lambda uid, tid: tid == "tenant-a"
        user = {"id": "u-tenant-admin", "role": "user"}
        self.assertTrue(h._can_manage_tenant(user, "tenant-a"))
        self.assertFalse(h._can_manage_tenant(user, "tenant-b"))

    def test_missing_user_is_denied(self):
        h = self.handler()
        self.assertFalse(h._can_manage_tenant(None, "tenant-a"))

    def test_role_change_checks_permission_before_store(self):
        h = self.handler()
        h.store = Mock()
        h.product = Mock()
        h._send = Mock()
        h._can_manage_tenant = Mock(return_value=False)
        h._tenant_member_role({"id": "u", "username": "u", "role": "user"},
                              "tenant-a", "member-1", {"role": "admin"})
        h.store.set_tenant_member_role.assert_not_called()
        h._send.assert_called_once_with(403, {"error": "tenant admin required"})

    def test_role_change_persists_membership_role_only(self):
        h = self.handler()
        h.store = Mock()
        h.store.set_tenant_member_role.return_value = {
            "tenant_id": "tenant-a", "user_id": "member-1", "role": "admin"}
        h.product = Mock()
        h._send = Mock()
        h._can_manage_tenant = Mock(return_value=True)
        h._tenant_member_role({"id": "u", "username": "u", "role": "user"},
                              "tenant-a", "member-1", {"role": "admin"})
        h.store.set_tenant_member_role.assert_called_once_with(
            "tenant-a", "member-1", "admin")
        h.product.audit.assert_called_once()
        h._send.assert_called_once_with(200, {
            "tenant_id": "tenant-a", "user_id": "member-1", "role": "admin"})


if __name__ == "__main__":
    unittest.main()
