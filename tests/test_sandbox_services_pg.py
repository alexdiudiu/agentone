"""PostgreSQL checks for v60.5b sandbox service foundation."""
import os
import unittest
import uuid

from agentone.capabilities import CapabilityStore
from agentone.sandbox_services import SandboxServiceStore
from agentone.store import PlatformStore, token_hash
from provider.task_ledger import Ledger, ensure_test_database

DSN = os.environ.get("LEDGER_DSN")


@unittest.skipUnless(DSN, "LEDGER_DSN not set; skipping sandbox service tests")
class SandboxServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = Ledger(DSN)
        ensure_test_database(cls.db.current_database())
        cls.db.init_schema(reset=True)
        cls.store = PlatformStore(cls.db)
        cls.store.init()
        cls.caps = CapabilityStore(cls.db)
        cls.caps.init()
        cls.services = SandboxServiceStore(cls.db)

    def setUp(self):
        self.owner = self.store.create_user(
            "sandbox-" + uuid.uuid4().hex[:8],
            token_hash(uuid.uuid4().hex), "user")

    def tearDown(self):
        with self.db._tx() as con:
            con.run("""DELETE FROM tool_versions WHERE tool_id IN
                        (SELECT id FROM tools WHERE owner_id=:o
                          AND source='sandbox_service')""", o=self.owner)
            con.run("""DELETE FROM tools WHERE owner_id=:o
                          AND source='sandbox_service'""", o=self.owner)
            con.run("DELETE FROM sandbox_services WHERE owner_id=:o",
                    o=self.owner)
            con.run("DELETE FROM tenant_members WHERE user_id=:o",
                    o=self.owner)
            con.run("DELETE FROM platform_users WHERE id=:o", o=self.owner)

    def test_create_template_and_custom_services(self):
        code = self.services.create(self.owner, "code-svc", "code")
        self.assertEqual(code["template"], "code")
        self.assertEqual(code["versions"][0]["tools"], ["code_run"])
        self.assertTrue(code["versions"][0]["execution_enabled"])
        self.assertIn("code-tool", code["versions"][0]["image"])
        self.assertEqual(code["versions"][0]["state"], "DRAFT")
        self.assertIsNone(code["versions"][0]["tool_version_id"])
        code = self.services.publish(
            self.owner, code["id"], code["versions"][0]["id"])
        self.assertEqual(code["versions"][0]["state"], "ACTIVE")
        tv_id = code["versions"][0]["tool_version_id"]
        self.assertTrue(tv_id)
        normalized = self.caps.normalize(self.owner, {
            "tools": {"code": False, "browser": False},
            "tool_version_ids": [tv_id]})
        self.assertIn(tv_id, normalized["tool_version_ids"])
        self.assertNotIn("builtin-code-v1", normalized["tool_version_ids"])
        self.assertTrue(normalized["tools"]["code"])

        second = self.services.create(self.owner, "code-svc-2", "code")
        second = self.services.publish(
            self.owner, second["id"], second["versions"][0]["id"])
        second_tv = second["versions"][0]["tool_version_id"]
        with self.assertRaises(Exception):
            self.caps.normalize(self.owner, {
                "tool_version_ids": [tv_id, second_tv]})

        browser = self.services.create(self.owner, "browser-svc", "browser")
        self.assertEqual(browser["versions"][0]["tools"], ["browser_open"])
        self.assertTrue(browser["versions"][0]["execution_enabled"])

        aio = self.services.create(self.owner, "aio-svc", "aio")
        self.assertEqual(set(aio["versions"][0]["tools"]),
                         {"code_run", "browser_open"})
        self.assertTrue(aio["versions"][0]["execution_enabled"])
        aio = self.services.publish(
            self.owner, aio["id"], aio["versions"][0]["id"])
        self.assertEqual(len(aio["versions"][0]["tool_version_ids"]), 2)
        self.assertEqual(len(aio["versions"][0]["tool_version_ids"]), 2)
        normalized_aio = self.caps.normalize(self.owner, {
            "tool_version_ids": aio["versions"][0]["tool_version_ids"]})
        self.assertTrue(normalized_aio["tools"]["code"])
        self.assertTrue(normalized_aio["tools"]["browser"])
        with self.assertRaises(Exception):
            self.caps.normalize(self.owner, {
                "tool_version_ids": [tv_id] +
                    aio["versions"][0]["tool_version_ids"]})

        custom = self.services.create(
            self.owner, "custom-svc", "custom",
            image="registry.example.com/sandbox:1", tools=["my_tool"])
        self.assertFalse(custom["versions"][0]["execution_enabled"])
        self.assertEqual(custom["versions"][0]["tools"], ["my_tool"])
        self.assertIsNone(custom["versions"][0]["template_version_id"])

        custom_code = self.services.create(
            self.owner, "custom-code", "custom",
            image="registry.example.com/sandbox:code", tools=["code_run"])
        self.assertTrue(custom_code["versions"][0]["execution_enabled"])
        custom_code = self.services.publish(
            self.owner, custom_code["id"], custom_code["versions"][0]["id"])
        self.assertTrue(custom_code["versions"][0]["tool_version_id"])
        custom_norm = self.caps.normalize(self.owner, {
            "tool_version_ids": [custom_code["versions"][0]["tool_version_id"]]})
        self.assertTrue(custom_norm["tools"]["code"])

        listed = {item["name"]: item for item in
                  self.services.list(self.owner)}
        self.assertEqual(set(listed), {"code-svc", "code-svc-2",
                                       "browser-svc", "aio-svc",
                                       "custom-svc", "custom-code"})
        self.assertEqual(listed["code-svc"]["latest_seq"], 1)

        again = self.services.create_version(self.owner, code["id"])
        self.assertEqual(again["versions"][0]["seq"], 2)
        self.assertEqual(again["versions"][1]["seq"], 1)

    def test_custom_requires_image_and_name_is_unique(self):
        with self.assertRaises(Exception):
            self.services.create(self.owner, "bad-custom", "custom")
        self.services.create(self.owner, "dup", "code")
        with self.assertRaises(Exception):
            self.services.create(self.owner, "dup", "browser")

    def test_lifecycle_offline_and_delete(self):
        service = self.services.create(self.owner, "life-svc", "code")
        with self.assertRaises(Exception):
            self.services.transition(self.owner, service["id"], "delete",
                                     expected_state="ACTIVE")
        off = self.services.transition(self.owner, service["id"], "offline",
                                       expected_state="ACTIVE")
        self.assertEqual(off["state"], "OFFLINE")
        deleted = self.services.transition(self.owner, service["id"], "delete",
                                           expected_state="OFFLINE")
        self.assertEqual(deleted["state"], "DELETED")
        self.assertEqual(self.services.list(self.owner), [])


if __name__ == "__main__":
    unittest.main()
