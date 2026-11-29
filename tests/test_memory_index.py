"""Memory vector-index mapping and embedding contract (no services needed)."""

import contextlib
import unittest
from unittest import mock

from agentone import ai, capabilities, config, memory_engine, memory_index


class FakeLedger:
    @contextlib.contextmanager
    def _tx(self):
        yield self

    def run(self, sql, **params):
        return []


class MemoryIndexMappingTests(unittest.TestCase):
    def test_combined_memory_budget_preserves_sources_and_whole_facts(self):
        facts = [{"id": "long", "text": "x" * 2001, "revision": 1},
                 {"id": "session", "text": "中" * 1500, "revision": 2,
                  "source_turn_id": "turn-1"},
                 {"id": "small", "text": "y" * 500, "revision": 3},
                 {"id": "overflow", "text": "z", "revision": 4}]
        result = capabilities.budget_memory_facts(facts)
        self.assertEqual([fact["id"] for fact in result], ["session", "small"])
        self.assertEqual(sum(len(fact["text"]) for fact in result), 2000)
        self.assertEqual(result[0]["source_turn_id"], "turn-1")
        self.assertEqual(result[0]["revision"], 2)
        self.assertIsNot(result[0], facts[1])
        self.assertEqual(capabilities.budget_memory_facts(facts, 0), [])

    def test_item_text_includes_key_and_value(self):
        row = {"key": "refund_limit", "value": "500 USD"}
        self.assertEqual(memory_index.text_of(row, "item"),
                         "refund_limit: 500 USD")

    def test_fact_text_is_the_fact(self):
        self.assertEqual(memory_index.text_of({"text": "退款需主管审批"}, "fact"),
                         "退款需主管审批")

    def test_payload_carries_scope_and_omits_content(self):
        row = {"id": "f1", "owner_id": "o1", "application_id": "a1",
               "end_user_id": "u1", "agent_id": "g1", "session_id": "s1",
               "scope": "long_term", "text": "secret", "state": "ACTIVE",
               "sha256": "abc"}
        payload = memory_index.payload_of(row, "fact")
        self.assertEqual(payload["owner_id"], "o1")
        self.assertEqual(payload["scope"], "long_term")
        self.assertEqual(payload["revision"], 0)
        self.assertNotIn("text", payload)

    def test_unknown_target_is_rejected(self):
        with self.assertRaises(ValueError):
            memory_index._table("other")


class ScopedStoreTests(unittest.TestCase):
    def test_bound_scope_rejects_model_supplied_owner(self):
        store = memory_engine.PgFactStore(
            FakeLedger(), scope={"owner_id": "o1", "agent_id": "g1",
                                 "session_id": None, "scope": "long_term"})
        with self.assertRaises(ValueError):
            store._scope({"user_id": "o2"})

    def test_row_must_match_application_and_end_user(self):
        scope = {"owner_id": "o1", "agent_id": "g1", "session_id": None,
                 "scope": "long_term", "application_id": "a1",
                 "end_user_id": "u1"}
        row = {"owner_id": "o1", "agent_id": "g1", "session_id": None,
               "scope": "long_term", "application_id": "a2",
               "end_user_id": "u1"}
        self.assertFalse(memory_engine._row_matches(row, scope))
        row["application_id"] = "a1"
        self.assertTrue(memory_engine._row_matches(row, scope))

    def test_point_payload_carries_both_canonical_and_engine_keys(self):
        store = memory_engine.PgFactStore(FakeLedger())
        payload = store._row_payload({
            "owner_id": "o1", "agent_id": "g1", "session_id": "s1",
            "scope": "session", "text": "fact", "sha256": "h",
            "state": "ACTIVE", "revision": 2})
        self.assertEqual(payload["owner_id"], "o1")
        self.assertEqual(payload["user_id"], "o1")
        self.assertEqual(payload["session_id"], "s1")
        self.assertEqual(payload["run_id"], "s1")
        self.assertEqual(payload["data"], "fact")


class IndexGenerationTests(unittest.TestCase):
    def test_runtime_lookup_preserves_rank_and_discards_stale_or_duplicate_points(self):
        ledger = FakeLedger()
        store = capabilities.CapabilityStore(ledger)
        points = [{"id": "stale", "payload": {"record_id": "f1", "revision": 1}},
                  {"id": "f2", "payload": {"revision": 1}},
                  {"id": "new", "payload": {"record_id": "f1", "revision": 2}},
                  {"id": "f1", "payload": {"revision": 2}}]
        rows = [("f1", "new fact", "long_term", None, None, 2),
                ("f2", "legacy fact", "long_term", None, None, 1)]
        with mock.patch.object(ledger, "run", return_value=rows) as read, \
                mock.patch.object(ai, "embed", return_value=[[0.0]]), \
                mock.patch.object(ai, "search", return_value={"result": points}):
            hits = store.memory_facts_context({"owner_id": "o", "agent_id": "g"}, query="fact")
        self.assertEqual([fact["id"] for fact in hits], ["f2", "f1"])
        self.assertIn("state='ACTIVE'", read.call_args.args[0])
        self.assertIn("end_user_id IS NULL", read.call_args.args[0])

    def test_stale_revision_is_skipped(self):
        row = {"id": "f1", "revision": 3, "state": "ACTIVE"}
        with mock.patch.object(memory_index, "load", return_value=row), \
                mock.patch.object(memory_index.ai, "delete") as delete, \
                mock.patch.object(memory_index.ai, "upsert") as upsert:
            out = memory_index.index_one(
                FakeLedger(), "fact", "f1", "o1", "upsert", revision=2)
        self.assertEqual(out["skipped"], "stale")
        delete.assert_not_called()
        upsert.assert_not_called()

    def test_delete_does_not_remove_an_active_fact(self):
        row = {"id": "f1", "revision": 3, "state": "ACTIVE"}
        with mock.patch.object(memory_index, "load", return_value=row), \
                mock.patch.object(memory_index.ai, "delete") as delete:
            out = memory_index.index_one(
                FakeLedger(), "fact", "f1", "o1", "delete", revision=3)
        self.assertEqual(out["skipped"], "active")
        delete.assert_not_called()


class EmbeddingContractTests(unittest.TestCase):
    def test_dimension_mismatch_is_rejected(self):
        with mock.patch.object(ai, "_request",
                               return_value={"embeddings": [[0.0] * 8]}):
            with self.assertRaises(ai.AiError):
                ai.embed(["x"])

    def test_embedding_count_mismatch_is_rejected(self):
        good = [0.0] * config.MEMORY_EMBED_DIM
        with mock.patch.object(ai, "_request",
                               return_value={"embeddings": [good]}):
            with self.assertRaises(ai.AiError):
                ai.embed(["x", "y"])

    def test_embed_accepts_configured_dimension(self):
        good = [0.0] * config.MEMORY_EMBED_DIM
        with mock.patch.object(ai, "_request",
                               return_value={"embeddings": [good]}):
            self.assertEqual(len(ai.embed(["x"])[0]),
                             config.MEMORY_EMBED_DIM)


if __name__ == "__main__":
    unittest.main()
