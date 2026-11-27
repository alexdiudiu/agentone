"""Tool submission idempotency keys (no database required)."""

import unittest

from agentone.api import _tool_idempotency_key


class ToolIdempotencyKeyTests(unittest.TestCase):
    def test_same_parent_and_payload_reuse_the_key(self):
        payload = {"kind": "code_tool", "command": "print(1)"}
        self.assertEqual(
            _tool_idempotency_key("job-1", "code_tool", payload),
            _tool_idempotency_key("job-1", "code_tool", dict(payload)),
        )

    def test_key_is_stable_across_dict_order(self):
        first = {"kind": "browser_tool", "url": "https://example.test/a",
                 "action": "inspect"}
        second = {"action": "inspect", "kind": "browser_tool",
                  "url": "https://example.test/a"}
        self.assertEqual(
            _tool_idempotency_key("job-1", "browser_tool", first),
            _tool_idempotency_key("job-1", "browser_tool", second),
        )

    def test_different_parent_or_payload_never_collides(self):
        payload = {"kind": "code_tool", "command": "print(1)"}
        self.assertNotEqual(
            _tool_idempotency_key("job-1", "code_tool", payload),
            _tool_idempotency_key("job-2", "code_tool", payload),
        )
        self.assertNotEqual(
            _tool_idempotency_key("job-1", "code_tool", payload),
            _tool_idempotency_key("job-1", "code_tool",
                                  {"kind": "code_tool", "command": "print(2)"}),
        )

    def test_no_parent_turn_means_no_deduplication(self):
        self.assertIsNone(
            _tool_idempotency_key(None, "code_tool", {"command": "print(1)"}))


if __name__ == "__main__":
    unittest.main()
