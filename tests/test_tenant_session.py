"""Tenant session credentials (local, no database).

The cloud-style context switch is a signed, short-lived token bound to
(account, tenant).  These checks pin down the signature, expiry and the kind
separation from workload credentials.
"""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentone import workload_token as wt

KEY = "local-test-key"


class TenantSessionTokenTests(unittest.TestCase):
    def test_round_trip_carries_account_and_tenant(self):
        token = wt.issue_tenant_session(KEY, "user-1", "tenant-a", ttl=60)
        payload = wt.verify_tenant_session(KEY, token)
        self.assertIsNotNone(payload)
        self.assertEqual(payload["u"], "user-1")
        self.assertEqual(payload["tid"], "tenant-a")
        self.assertEqual(payload["k"], "tenant-session")

    def test_expired_token_is_rejected(self):
        token = wt.issue_tenant_session(KEY, "user-1", "tenant-a", ttl=-5)
        self.assertIsNone(wt.verify_tenant_session(KEY, token))

    def test_tampered_token_is_rejected(self):
        token = wt.issue_tenant_session(KEY, "user-1", "tenant-a", ttl=60)
        raw, _, sig = token.rpartition(".")
        forged = raw[:-1] + ("A" if raw[-1] != "A" else "B") + "." + sig
        self.assertIsNone(wt.verify_tenant_session(KEY, forged))
        self.assertIsNone(wt.verify_tenant_session("other-key", token))

    def test_tenant_session_is_not_a_workload_credential(self):
        token = wt.issue_tenant_session(KEY, "user-1", "tenant-a", ttl=60)
        self.assertIsNone(wt.verify(KEY, token))
        workload = wt.issue(KEY, "tenant-a", "agent-1", "job-1", ttl=60,
                            prefixes=["agents/agent-1/"], resources=["files"])
        self.assertIsNone(wt.verify_tenant_session(KEY, workload))

    def test_expiry_is_in_the_future(self):
        token = wt.issue_tenant_session(KEY, "u", "t", ttl=10)
        payload = wt.verify_tenant_session(KEY, token)
        self.assertTrue(payload["exp"] > int(time.time()))


if __name__ == "__main__":
    unittest.main()
