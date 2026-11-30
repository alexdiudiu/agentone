"""Image catalog governance: owner ACL, digests, quota, scan/approval, capture."""

import os
import time
import unittest
from unittest import mock

from agentone import config, images

DSN = os.environ.get("LEDGER_DSN")
GIB = 1024 ** 3
DIGEST = "sha256:" + "a" * 64


class ImageHelperTests(unittest.TestCase):
    def test_names_and_digests_are_strict(self):
        self.assertTrue(images.NAME.match("team-a.images_1"))
        for bad in ("A", "-abc", "a", "with space", ""):
            self.assertFalse(images.NAME.match(bad), bad)
        self.assertTrue(images.DIGEST.match(DIGEST))
        self.assertFalse(images.DIGEST.match("sha256:short"))
        self.assertFalse(images.DIGEST.match("sha512:" + "a" * 64))

    def test_htpasswd_digest_is_bcrypt_when_backend_exists(self):
        try:
            line = images.htpasswd_digest("secret")
        except images.ImageError:
            self.skipTest("blowfish backend unavailable")
        self.assertTrue(line.startswith("$2"))
        self.assertEqual(len(line), 60)
        self.assertNotIn("secret", line)

    def test_signed_token_round_trip_and_expiry(self):
        claims = {"cid": "c1", "repo": "r1", "act": ["pull"],
                  "exp": int(time.time()) + 60}
        token = images.sign_credential(claims, "secret")
        self.assertEqual(images.verify_credential_token(token, "secret"), claims)
        self.assertIsNone(images.verify_credential_token(token, "other"))
        self.assertIsNone(images.verify_credential_token(token + "x", "secret"))
        self.assertIsNone(images.verify_credential_token(
            token, "secret", now=time.time() + 120))
        self.assertIsNone(images.verify_credential_token(token, ""))

    def test_signing_requires_key(self):
        with self.assertRaises(ValueError):
            images.sign_credential({"exp": 1}, None)


@unittest.skipUnless(DSN, "LEDGER_DSN not set; skipping image PostgreSQL tests")
class ImagePostgresTests(unittest.TestCase):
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
        cls.images = images.ImageStore(cls.db)
        cls.images.init()

    def setUp(self):
        with self.db._tx() as con:
            for table in ("registry_accounts", "image_captures",
                          "image_credentials", "image_versions",
                          "image_repositories"):
                con.run("DELETE FROM %s" % table)
            con.run("INSERT INTO platform_users(id,username,token_hash,role) "
                    "VALUES('u1','u1','h1','user'),('u2','u2','h2','user') "
                    "ON CONFLICT (id) DO NOTHING")

    def test_repository_is_owner_scoped_and_unique(self):
        repo = self.images.create_repository("u1", "team-a")
        self.assertEqual(repo["namespace"], "agentone/u1/team-a")
        self.assertEqual([r["id"] for r in self.images.list_repositories("u1")],
                         [repo["id"]])
        self.assertEqual(self.images.list_repositories("u2"), [])
        with self.assertRaises(images.ImageError):
            self.images.create_repository("u1", "team-a")
        with self.assertRaises(images.ImageError):
            self.images.create_repository("u1", "Bad Name")

    def test_version_quota_and_duplicate_digest(self):
        repo = self.images.create_repository("u1", "quota", quota_bytes=GIB)
        version = self.images.register_version(
            "u1", repo["id"], DIGEST, "container", GIB // 2)
        self.assertEqual(version["scan_state"], "PENDING")
        self.assertEqual(version["approval_state"], "PENDING")
        again = self.images.register_version(
            "u1", repo["id"], DIGEST, "container", GIB // 2)
        self.assertEqual(again["id"], version["id"])
        with self.assertRaisesRegex(images.ImageError, "quota"):
            self.images.register_version(
                "u1", repo["id"], "sha256:" + "b" * 64, "container", GIB)
        with self.assertRaisesRegex(images.ImageError, "digest"):
            self.images.register_version(
                "u1", repo["id"], "latest", "container", 1)
        with self.assertRaisesRegex(images.ImageError, "runtime kind"):
            self.images.register_version(
                "u1", repo["id"], "sha256:" + "c" * 64, "vm", 1)

    def test_scan_then_approval_gates_deployment(self):
        repo = self.images.create_repository("u1", "gate")
        version = self.images.register_version(
            "u1", repo["id"], DIGEST, "container", 1024)
        with self.assertRaisesRegex(images.ImageError, "scan must pass"):
            self.images.decide_version("u1", version["id"], "approve", "u1")
        self.images.record_scan("u1", version["id"], True,
                                summary={"critical": 0}, sbom={"packages": 3})
        with self.assertRaisesRegex(images.ImageError, "not approved"):
            self.images.deployable("u1", version["id"])
        self.images.decide_version("u1", version["id"], "approve", "u1")
        deployed = self.images.deployable("u1", version["id"])
        self.assertEqual(deployed["digest"], DIGEST)
        with self.assertRaisesRegex(images.ImageError, "already decided"):
            self.images.decide_version("u1", version["id"], "reject", "u1")
        with self.assertRaises(images.ImageError):
            self.images.deployable("u2", version["id"])

    def test_failed_scan_blocks_approval(self):
        repo = self.images.create_repository("u1", "failscan")
        version = self.images.register_version(
            "u1", repo["id"], DIGEST, "container", 1024)
        self.images.record_scan("u1", version["id"], False,
                                summary={"critical": 2})
        with self.assertRaisesRegex(images.ImageError, "scan must pass"):
            self.images.decide_version("u1", version["id"], "approve", "u1")
        self.images.decide_version("u1", version["id"], "reject", "u1")

    def test_capture_is_disabled_by_default(self):
        repo = self.images.create_repository("u1", "capture")
        with self.assertRaisesRegex(images.ImageError, "disabled"):
            self.images.request_capture("u1", repo["id"], "container", "job-1")
        with self.assertRaisesRegex(images.ImageError, "disabled"):
            self.images.register_version(
                "u1", repo["id"], DIGEST, "container", 1,
                source="capture", source_ref="job-1")
        self.images.set_capture("u1", repo["id"], True)
        capture = self.images.request_capture(
            "u1", repo["id"], "container", "job-1")
        self.assertEqual(capture["state"], "REQUESTED")
        self.assertEqual(len(self.images.list_captures("u1", repo["id"])), 1)

    def test_registry_account_verifies_basic_password_and_actions(self):
        repo = self.images.create_repository("u1", "basic")
        account = self.images.issue_registry_account(
            "u1", repo["id"], actions=("pull",))
        verified = self.images.verify_registry_account(
            account["username"], account["password"])
        self.assertEqual(verified["repository_id"], repo["id"])
        self.assertEqual(verified["actions"], ["pull"])
        self.assertEqual(verified["namespace"], repo["namespace"])
        with self.assertRaises(images.ImageError):
            self.images.verify_registry_account(account["username"], "wrong")
        self.assertEqual(
            self.images.repository_by_namespace(repo["namespace"])["id"],
            repo["id"])

    def test_registry_accounts_are_single_active_and_htpasswd_render(self):
        repo = self.images.create_repository("u1", "accounts")
        first = self.images.issue_registry_account("u1", repo["id"])
        self.assertTrue(first["username"].startswith("u-"))
        second = self.images.issue_registry_account("u1", repo["id"])
        accounts = self.images.list_registry_accounts("u1", repo["id"])
        self.assertEqual(sum(1 for a in accounts if a["state"] == "ACTIVE"), 1)
        self.assertEqual(accounts[0]["username"], second["username"])
        rendered = self.images.render_htpasswd()
        self.assertIn(second["username"] + ":$2", rendered)
        self.assertNotIn(first["username"], rendered)
        self.images.revoke_registry_account("u1", second["id"])
        self.assertEqual(self.images.render_htpasswd(), "")
        with self.assertRaises(images.ImageError):
            self.images.revoke_registry_account("u2", second["id"])

    def test_credentials_are_signed_revocable_and_owner_scoped(self):
        repo = self.images.create_repository("u1", "creds")
        with mock.patch.object(config, "IMAGE_TOKEN_KEY", ""):
            with self.assertRaisesRegex(images.ImageError, "signing key"):
                self.images.issue_credential("u1", repo["id"])
        with mock.patch.object(config, "IMAGE_TOKEN_KEY", "test-key"):
            credential = self.images.issue_credential(
                "u1", repo["id"], actions=("pull",), ttl=300)
            claims = self.images.verify_image_token(credential["token"])
            self.assertEqual(claims["cid"], credential["id"])
            self.assertEqual(claims["act"], ["pull"])
            with self.assertRaises(images.ImageError):
                self.images.revoke_credential("u2", credential["id"])
            with self.assertRaises(images.ImageError):
                self.images.authorize_action(
                    credential["token"], "another-repository", "pull")
            with self.assertRaises(images.ImageError):
                self.images.authorize_action(credential["token"], repo["id"], "push")
            self.assertEqual(
                self.images.authorize_action(
                    credential["token"], repo["id"], "pull")["cid"],
                credential["id"])
            self.images.revoke_credential("u1", credential["id"])
            with self.assertRaises(images.ImageError):
                self.images.verify_image_token(credential["token"])


if __name__ == "__main__":
    unittest.main()
