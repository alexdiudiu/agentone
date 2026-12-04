"""Registry v2 token auth: scope parsing, account scope and RS256 signing."""

import json
import tempfile
import time
import unittest

from agentone import images, registry_token

try:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding, rsa
    HAS_CRYPTO = True
except Exception:
    HAS_CRYPTO = False


class FakeStore:
    def __init__(self, actions=("pull",), repo="r1", namespace="ns1"):
        self.actions = list(actions)
        self.repo = repo
        self.namespace = namespace

    def verify_registry_account(self, username, password):
        if (username, password) != ("u", "p"):
            raise images.ImageError("invalid registry credentials")
        return {"id": "a1", "repository_id": self.repo,
                "actions": self.actions, "namespace": self.namespace}

    def repository_by_namespace(self, namespace):
        return {"id": self.repo} if namespace == self.namespace else None


class TenantStore(FakeStore):
    def verify_registry_account(self, username, password):
        if (username, password) != ("u", "p"):
            raise images.ImageError("invalid registry credentials")
        return {"id": "t1", "repository_id": None, "actions": ["pull"],
                "scope": "tenant", "tenant_id": "default"}

    def repository_by_namespace(self, namespace):
        if namespace in ("ns1", "ns2"):
            return {"id": "r-" + namespace, "tenant_id": "default"}
        if namespace == "foreign":
            return {"id": "r-foreign", "tenant_id": "other"}
        return None


class ScopeTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(registry_token.parse_scope("repository:ns1:pull,push"),
                         {"type": "repository", "name": "ns1",
                          "actions": ["pull", "push"]})
        for bad in ("ns1:pull", "repository:ns1:", "repository:ns1:delete"):
            with self.assertRaises(images.ImageError):
                registry_token.parse_scope(bad)

    def test_own_repository_pull_allowed(self):
        _, access = registry_token.authorize_scopes(
            FakeStore(), "u", "p", ["repository:ns1:pull"])
        self.assertEqual(access, [{"type": "repository", "name": "ns1",
                                   "actions": ["pull"]}])

    def test_action_and_cross_repository_are_denied(self):
        with self.assertRaises(images.ImageError):
            registry_token.authorize_scopes(FakeStore(actions=("pull",)), "u", "p",
                                            ["repository:ns1:pull,push"])
        with self.assertRaises(images.ImageError):
            registry_token.authorize_scopes(FakeStore(), "u", "p",
                                            ["repository:other:pull"])

    def test_tenant_puller_covers_repositories_in_the_same_tenant(self):
        _, access = registry_token.authorize_scopes(
            TenantStore(), "u", "p", ["repository:ns2:pull"])
        self.assertEqual(access[0]["name"], "ns2")
        with self.assertRaises(images.ImageError):
            registry_token.authorize_scopes(
                TenantStore(), "u", "p", ["repository:foreign:pull"])
        with self.assertRaises(images.ImageError):
            registry_token.authorize_scopes(
                TenantStore(), "u", "p", ["repository:ns1:pull,push"])

    def test_bad_password_is_denied(self):
        with self.assertRaises(images.ImageError):
            registry_token.authorize_scopes(FakeStore(), "u", "wrong",
                                            ["repository:ns1:pull"])


@unittest.skipUnless(HAS_CRYPTO, "cryptography is not installed")
class SigningTests(unittest.TestCase):
    def test_signed_token_claims_and_scope(self):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption())
        with tempfile.NamedTemporaryFile() as handle:
            handle.write(pem)
            handle.flush()
            token, claims = registry_token.issue_token(
                FakeStore(), "u", "p", ["repository:ns1:pull"],
                "agentone-registry", handle.name, ttl=300)
        header, payload, signature = token.split(".")
        key.public_key().verify(
            registry_token._unb64(signature),
            (header + "." + payload).encode(),
            padding.PKCS1v15(), hashes.SHA256())
        decoded_header = json.loads(registry_token._unb64(header))
        # Distribution matches the JWT kid against the libtrust key ID.
        self.assertEqual(decoded_header["kid"],
                         registry_token.key_id(key.public_key()))
        self.assertRegex(decoded_header["kid"],
                         r"^[A-Z2-7]{4}(:[A-Z2-7]{4}){11}$")
        decoded = json.loads(registry_token._unb64(payload))
        self.assertEqual(decoded["aud"], "agentone-registry")
        self.assertEqual(decoded["access"], claims["access"])
        self.assertGreater(decoded["exp"], time.time())


if __name__ == "__main__":
    unittest.main()
