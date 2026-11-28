"""Mem0 engine wiring: storage adapters stay ours, Mem0 only extracts."""

import contextlib
import unittest
from unittest import mock

from agentone import config, memory_engine

try:
    import mem0  # noqa: F401
    HAS_MEM0 = True
except Exception:
    HAS_MEM0 = False


class FakeLedger:
    def __init__(self):
        self.calls = []

    @contextlib.contextmanager
    def _tx(self):
        yield self

    def run(self, sql, **params):
        self.calls.append((sql, params))
        if "SELECT owner_id FROM memory_facts" in sql:
            return [("owner-1",)]
        return []


class BridgeEmbedderTests(unittest.TestCase):
    def test_message_list_is_flattened(self):
        with mock.patch.object(memory_engine.ai, "embed",
                               return_value=[[0.0] * config.MEMORY_EMBED_DIM]) as call:
            memory_engine.BridgeEmbedder().embed(
                [{"role": "user", "content": "a"},
                 {"role": "assistant", "content": "b"}], "search")
        self.assertEqual(call.call_args.args[0], ["a\nb"])

    def test_batch_delegates_to_one_embed_call(self):
        vectors = [[0.0] * config.MEMORY_EMBED_DIM for _ in range(2)]
        with mock.patch.object(memory_engine.ai, "embed",
                               return_value=vectors) as call:
            out = memory_engine.BridgeEmbedder().embed_batch(["x", "y"])
        self.assertEqual(len(out), 2)
        self.assertEqual(call.call_args.args[0], ["x", "y"])


class EntityStoreTests(unittest.TestCase):
    def test_entities_are_discarded(self):
        store = memory_engine.NullEntityStore()
        store.insert([[0.1]], [{"data": "x"}], ["id"])
        self.assertEqual(store.list(), ([], None))
        self.assertEqual(store.search_batch(["x"], [[0.1]]), [[]])


class HistoryTests(unittest.TestCase):
    def test_history_writes_events_not_sqlite(self):
        ledger = FakeLedger()
        memory_engine.PgHistory(ledger).add_history(
            "fact-1", None, "new fact", "ADD")
        sql, params = ledger.calls[-1]
        self.assertIn("INSERT INTO memory_events", sql)
        self.assertEqual(params["f"], "fact-1")
        self.assertEqual(params["o"], "owner-1")


@unittest.skipUnless(HAS_MEM0, "mem0ai is not installed")
class EngineWiringTests(unittest.TestCase):
    def test_engine_uses_our_adapters(self):
        with mock.patch.object(config, "MODEL_NAME", "test-model"), \
                mock.patch.object(config, "MODEL_KEY", "test-key"), \
                mock.patch.object(config, "MODEL_BASE_URL", "http://model.test"):
            engine = memory_engine.build_engine(FakeLedger())
        self.assertIsInstance(engine.vector_store, memory_engine.PgFactStore)
        self.assertIsInstance(engine.db, memory_engine.PgHistory)
        self.assertIsInstance(engine._entity_store,
                              memory_engine.NullEntityStore)
        self.assertIsInstance(engine.embedding_model,
                              memory_engine.BridgeEmbedder)


if __name__ == "__main__":
    unittest.main()
