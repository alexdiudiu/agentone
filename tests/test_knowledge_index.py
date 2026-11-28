"""Knowledge chunking and vector-search fallback (no services needed)."""

import contextlib
import unittest
from unittest import mock

from agentone.capabilities import CapabilityStore

from agentone import knowledge_index


class FakeLedger:
    def __init__(self, ready=None):
        self.ready = ready or []

    @contextlib.contextmanager
    def _tx(self):
        yield self

    def run(self, sql, **params):
        if "knowledge_ingestions" in sql and "state='READY'" in sql:
            return [(v,) for v in self.ready]
        return []


class ChunkingTests(unittest.TestCase):
    def test_short_document_is_one_chunk(self):
        self.assertEqual(knowledge_index.chunk_text("第一段\n\n第二段"),
                         ["第一段\n\n第二段"])

    def test_long_paragraph_is_split_within_budget(self):
        chunks = knowledge_index.chunk_text("x" * 2500, size=800, overlap=100)
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 800)

    def test_chunk_limit_is_enforced(self):
        content = "\n\n".join("x" * 800 for _ in range(60))
        chunks = knowledge_index.chunk_text(content, limit=50)
        self.assertEqual(len(chunks), 50)

    def test_empty_content_has_no_chunks(self):
        self.assertEqual(knowledge_index.chunk_text(" \n\n "), [])


class IngestionStatusSqlTests(unittest.TestCase):
    def test_status_insert_column_and_value_counts_match(self):
        class Capture:
            def __init__(self):
                self.sql = ""

            @contextlib.contextmanager
            def _tx(self):
                yield self

            def run(self, sql, **params):
                self.sql = sql
                return []

        ledger = Capture()
        knowledge_index._status(ledger, "v1", "READY", "index",
                                chunk_count=1, truncated=True,
                                omitted_chunks=2)
        columns = ledger.sql.split("(", 1)[1].split(")", 1)[0]
        values = ledger.sql.split("VALUES(", 1)[1].split(")", 1)[0]
        self.assertEqual(len([c for c in columns.split(",") if c.strip()]),
                         len([v for v in values.split(",") if v.strip()]))


class MemoryBindingNormalizationTests(unittest.TestCase):
    def test_auto_extract_survives_normalization(self):
        caps = CapabilityStore(FakeLedger()).normalize("owner", {
            "memory": {"long_term": True, "auto_extract": True,
                       "scope": "long_term"}})
        self.assertTrue(caps["memory"]["auto_extract"])
        self.assertEqual(caps["memory"]["scope"], "long_term")

    def test_loop_budgets_are_normalized_and_clamped(self):
        caps = CapabilityStore(FakeLedger()).normalize("owner", {
            "loop": {"max_steps": 99, "max_model_calls": 0,
                     "max_tool_calls": "7"}})
        self.assertEqual(caps["loop"]["max_steps"], 12)
        self.assertEqual(caps["loop"]["max_model_calls"], 1)
        self.assertEqual(caps["loop"]["max_tool_calls"], 7)
        self.assertEqual(caps["loop"]["timeout_seconds"], 1800)

    def test_loop_defaults_when_absent(self):
        caps = CapabilityStore(FakeLedger()).normalize("owner", {})
        self.assertEqual(caps["loop"]["max_steps"], 6)

    def test_auto_extract_requires_its_scope_bound(self):
        with self.assertRaises(Exception):
            CapabilityStore(FakeLedger()).normalize("owner", {
                "memory": {"session": True, "long_term": False,
                           "auto_extract": True, "scope": "long_term"}})


class VectorFallbackTests(unittest.TestCase):
    def test_search_returns_none_without_ready_versions(self):
        self.assertIsNone(knowledge_index.search(
            FakeLedger(), "owner", ["v1"], "退款"))

    def test_search_returns_empty_when_qdrant_has_no_hits(self):
        ledger = FakeLedger(ready=["v1"])
        with mock.patch.object(knowledge_index.ai, "embed",
                               return_value=[[0.0] * 1024]), \
                mock.patch.object(knowledge_index.ai, "search",
                                  return_value={"result": []}):
            self.assertEqual(knowledge_index.search(
                ledger, "owner", ["v1"], "退款"), [])

    def test_vector_failure_returns_none_for_lexical_fallback(self):
        ledger = FakeLedger(ready=["v1"])
        with mock.patch.object(knowledge_index.ai, "embed",
                               side_effect=RuntimeError("down")):
            self.assertIsNone(knowledge_index.search(
                ledger, "owner", ["v1"], "退款"))


if __name__ == "__main__":
    unittest.main()
