"""Tenant boundary helpers: principal shape and idempotent columns."""

import unittest

from agentone import tenancy


class FakeConnection:
    def __init__(self):
        self.statements = []

    def run(self, statement, **params):
        self.statements.append((statement, params))
        return []


class TenancyTests(unittest.TestCase):
    def test_principal_carries_tenant_and_keeps_owner(self):
        principal = tenancy.principal({"id": "u1", "role": "user"})
        self.assertEqual(principal["tenant_id"], tenancy.TENANT_ID)
        self.assertEqual(principal["id"], "u1")
        self.assertEqual(tenancy.of(principal), tenancy.TENANT_ID)
        self.assertEqual(tenancy.of(None), tenancy.TENANT_ID)

    def test_authorize_rejects_foreign_tenant_rows(self):
        principal = tenancy.principal({"id": "u1"})
        self.assertTrue(tenancy.authorize(principal, {"tenant_id": "default"}))
        self.assertTrue(tenancy.authorize(principal, {}))
        with self.assertRaises(tenancy.TenantDenied):
            tenancy.authorize(principal, {"tenant_id": "other"})

    def test_ensure_columns_is_idempotent_sql(self):
        con = FakeConnection()
        tenancy.ensure_columns(con, ("agents", "sessions"))
        self.assertEqual(len(con.statements), 2)
        for statement, _ in con.statements:
            self.assertIn("ADD COLUMN IF NOT EXISTS tenant_id", statement)
            self.assertIn("DEFAULT 'default'", statement)
        self.assertIn("agents", con.statements[0][0])
        self.assertIn("sessions", con.statements[1][0])


if __name__ == "__main__":
    unittest.main()
