"""Local password hashing helpers (no database)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentone.store import hash_password, verify_password


class PasswordHashTests(unittest.TestCase):
    def test_hash_roundtrip_and_wrong_password(self):
        encoded = hash_password("correct-horse-1")
        self.assertTrue(encoded.startswith("pbkdf2_sha256$"))
        self.assertNotIn("correct-horse-1", encoded)
        self.assertTrue(verify_password("correct-horse-1", encoded))
        self.assertFalse(verify_password("wrong-password", encoded))
        self.assertFalse(verify_password("", encoded))

    def test_password_policy(self):
        for value in ("short", "x" * 129):
            with self.assertRaises(ValueError):
                hash_password(value)
        with self.assertRaises(ValueError):
            hash_password("1234567")

    def test_invalid_encoded_value_is_rejected(self):
        self.assertFalse(verify_password("anything", None))
        self.assertFalse(verify_password("anything", "not-a-hash"))
        self.assertFalse(verify_password("anything", "pbkdf2_sha256$bad"))


if __name__ == "__main__":
    unittest.main()
