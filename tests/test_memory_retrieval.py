"""Two-track Memory retrieval (KV items + facts, semantic + lexical).

The unit class needs no database and patches Qdrant/embedding calls.  The
PostgreSQL class runs only when LEDGER_DSN points at a dedicated ``*_test``
database; it exercises the real pg8000 array parameters, exact NULL scoping and
revision/hash rehydration guards.
"""

import contextlib
import hashlib
import os
import threading
import unittest
from unittest import mock

from agentone import config, memory_retrieval

DSN = os.environ.get("LEDGER_DSN")


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _item(record_id, text, scope="long_term", revision=1, key=None,
          provenance="{}"):
    return (record_id, text, scope, revision, _sha(text), None,
            key or record_id, provenance)


def _fact(record_id, text, scope="long_term", revision=1, turn=None):
    return (record_id, text, scope, revision, _sha(text), turn, None, None)


class FakeCon:
    def __init__(self, ledger):
        self.ledger = ledger

    def run(self, sql, **params):
        table = "items" if "FROM memory_items" in sql else "facts"
        rows = list(self.ledger.rows[table])
        if "strpos" in sql:
            self.ledger.queries.append(("lexical", table, params))
            terms = [str(term).lower() for term in params.get("terms") or ()]
            return [row for row in self.ledger.lexical[table]
                    if (row[0], row[3]) in {(r[0], r[3]) for r in rows}
                    and any(term in row[1].lower() or term in str(row[6] or "").lower()
                            for term in terms)]
        if "id=ANY(:ids)" in sql:
            ids = set(params.get("ids") or ())
            self.ledger.queries.append(("ids", table, params))
            return [row for row in rows if row[0] in ids]
        return rows


class FakeLedger:
    def __init__(self, items=(), facts=()):
        self.rows = {"items": list(items), "facts": list(facts)}
        self.lexical = {"items": list(items), "facts": list(facts)}
        self.queries = []

    @contextlib.contextmanager
    def _tx(self):
        yield FakeCon(self)


CTX = {"owner_id": "owner-1", "agent_id": "agent-1",
       "application_id": None, "end_user_id": None,
       "session_id": None, "memory_instance_id": None}


class TermsTests(unittest.TestCase):
    def test_ascii_words_and_chinese_bigrams(self):
        tokens = memory_retrieval.terms("Hello世界你好 hello")
        self.assertIn("hello", tokens)
        self.assertIn("世界", tokens)
        self.assertIn("界你", tokens)
        self.assertIn("你好", tokens)
        self.assertEqual(tokens.count("hello"), 1)

    def test_single_chinese_character_stays_one_token(self):
        self.assertEqual(memory_retrieval.terms("好"), ["好"])

    def test_tokens_are_bounded(self):
        self.assertEqual(len(memory_retrieval.terms(" ".join(
            "w%03d" % i for i in range(200)))), 64)

    def test_empty_and_punctuation_only(self):
        self.assertEqual(memory_retrieval.terms(""), [])
        self.assertEqual(memory_retrieval.terms("!!! ---"), [])


class ExactKeyTests(unittest.TestCase):
    def test_ascii_boundaries(self):
        self.assertTrue(memory_retrieval._mentions("project", "my Project plan"))
        self.assertFalse(memory_retrieval._mentions("id", "idea board"))
        self.assertFalse(memory_retrieval._mentions("proj", "project plan"))
        self.assertTrue(memory_retrieval._mentions("user.name", "see user.name!"))
        self.assertFalse(memory_retrieval._mentions("", "anything"))
        self.assertFalse(memory_retrieval._mentions(None, "anything"))

    def test_cjk_key_still_matches_inside_longer_text(self):
        self.assertTrue(memory_retrieval._mentions("项目", "项目进度"))
        self.assertFalse(memory_retrieval._mentions("项目", "其他内容"))


class MemoryBudgetTests(unittest.TestCase):
    def test_whole_entries_keep_provenance_under_budget(self):
        from agentone.capabilities import budget_memory_facts
        facts = [{"text": "a" * 10, "revision": 1, "provenance": {"k": "v"}},
                 {"text": "b" * 10, "revision": 2}]
        selected = budget_memory_facts(facts, max_chars=15)
        self.assertEqual([row["text"] for row in selected], ["a" * 10])
        self.assertEqual(selected[0]["provenance"], {"k": "v"})
        self.assertEqual(facts[0]["text"], "a" * 10)  # input not mutated

    def test_empty_text_is_skipped_without_consuming_budget(self):
        from agentone.capabilities import budget_memory_facts
        selected = budget_memory_facts(
            [{"text": ""}, {"text": "字" * 5}], max_chars=5)
        self.assertEqual([row["text"] for row in selected], ["字" * 5])

    def test_zero_budget_returns_nothing(self):
        from agentone.capabilities import budget_memory_facts
        self.assertEqual(budget_memory_facts([{"text": "x"}], 0), [])


class ScopeSqlTests(unittest.TestCase):
    def test_null_dimensions_are_exact_not_omitted(self):
        where, params = memory_retrieval.scope_sql(CTX)
        for field in ("application_id", "end_user_id", "session_id",
                      "memory_instance_id"):
            self.assertIn(field + " IS NOT DISTINCT FROM CAST(:" + field + " AS TEXT)",
                          where)
            self.assertIn(field, params)
            self.assertIsNone(params[field])
        self.assertIn("agent_id=:agent", where)
        self.assertEqual(params["scope"], "long_term")

    def test_session_scope_uses_session_id(self):
        ctx = dict(CTX, session_id="session-1")
        where, params = memory_retrieval.scope_sql(ctx)
        self.assertEqual(params["scope"], "session")
        self.assertEqual(params["session_id"], "session-1")

    def test_instance_scope_replaces_agent_filter(self):
        ctx = dict(CTX, memory_instance_id="instance-1")
        where, params = memory_retrieval.scope_sql(ctx)
        self.assertNotIn("agent_id=:agent", where)
        self.assertEqual(params["memory_instance_id"], "instance-1")


class RetrieveUnitTests(unittest.TestCase):
    def test_empty_query_returns_empty_without_any_io(self):
        ledger = FakeLedger([_item("i1", "alpha")], [_fact("f1", "alpha")])
        with mock.patch.object(memory_retrieval.ai, "embed") as embed:
            self.assertEqual(memory_retrieval.retrieve(ledger, CTX, "   "), [])
            embed.assert_not_called()
        self.assertEqual(ledger.queries, [])

    def test_zero_or_negative_limit_returns_empty(self):
        ledger = FakeLedger([_item("i1", "alpha")], [])
        with mock.patch.object(memory_retrieval.ai, "embed",
                               return_value=[[0.0]]):
            self.assertEqual(memory_retrieval.retrieve(ledger, CTX, "alpha", 0), [])
            self.assertEqual(memory_retrieval.retrieve(ledger, CTX, "alpha", -3), [])

    def test_embedding_failure_degrades_to_lexical(self):
        ledger = FakeLedger([_item("i1", "alpha value", key="refdoc")],
                            [_fact("f1", "alpha fact")])
        with mock.patch.object(memory_retrieval.ai, "embed",
                               side_effect=RuntimeError("embedder down")), \
                mock.patch.object(memory_retrieval.ai, "search") as search:
            out = memory_retrieval.retrieve(ledger, CTX, "alpha")
            search.assert_not_called()
        self.assertEqual({row["id"] for row in out}, {"i1", "f1"})
        self.assertTrue(all(row["retrieval_sources"] == ["lexical"] for row in out))

    def test_vector_search_failure_retains_lexical(self):
        ledger = FakeLedger([], [_fact("f1", "alpha fact")])
        with mock.patch.object(memory_retrieval.ai, "embed",
                               return_value=[[0.0]]), \
                mock.patch.object(memory_retrieval.ai, "search",
                                  side_effect=RuntimeError("qdrant down")):
            out = memory_retrieval.retrieve(ledger, CTX, "alpha")
        self.assertEqual([row["id"] for row in out], ["f1"])

    def test_exact_key_boost_orders_first(self):
        items = [_item("i1", "alpha project notes", key="project")]
        facts = [_fact("f1", "alpha project alpha")]
        ledger = FakeLedger(items, facts)
        out = memory_retrieval.retrieve(ledger, CTX, "alpha project")
        self.assertEqual(out[0]["id"], "i1")
        self.assertIn("exact_key", out[0]["retrieval_sources"])

    def test_semantic_matches_join_lexical_sources(self):
        item = _item("i1", "alpha", key="refdoc")
        point = {"id": "p", "score": .9,
                 "payload": {"record_id": "i1", "revision": 1,
                             "sha256": item[4], "owner_id": "owner-1"}}
        ledger = FakeLedger([item], [])
        with mock.patch.object(memory_retrieval.ai, "embed",
                               return_value=[[0.0]]), \
                mock.patch.object(memory_retrieval.ai, "search",
                                  return_value={"result": [point]}):
            out = memory_retrieval.retrieve(ledger, CTX, "alpha")
        self.assertEqual(len(out), 1)
        self.assertEqual(sorted(out[0]["retrieval_sources"]),
                         ["lexical", "semantic"])

    def _semantic_point(self, row, score=.9, revision=None, sha=None):
        return {"id": "p", "score": score,
                "payload": {"record_id": row[0],
                            "revision": row[3] if revision is None else revision,
                            "sha256": row[4] if sha is None else sha,
                            "owner_id": "owner-1"}}

    def test_below_policy_score_is_rejected(self):
        fact = _fact("f1", "alpha fact")
        ledger = FakeLedger([], [fact])
        with mock.patch.object(memory_retrieval.ai, "embed",
                               return_value=[[0.0]]), \
                mock.patch.object(memory_retrieval.ai, "search",
                                  return_value={"result": [
                                      self._semantic_point(fact, .34)]}):
            out = memory_retrieval.retrieve(
                ledger, CTX, "unrelated tokens", 6)
        self.assertEqual(out, [])

    def test_stale_revision_or_hash_is_rejected(self):
        fact = _fact("f1", "alpha fact")
        ledger = FakeLedger([], [fact])
        for point in (self._semantic_point(fact, revision=2),
                      self._semantic_point(fact, sha="0" * 64)):
            ledger.queries.clear()
            with mock.patch.object(memory_retrieval.ai, "embed",
                                   return_value=[[0.0]]), \
                    mock.patch.object(memory_retrieval.ai, "search",
                                      return_value={"result": [point]}):
                out = memory_retrieval.retrieve(
                    ledger, CTX, "unrelated tokens", 6)
            self.assertEqual(out, [])

    def test_concurrent_delete_after_ranking_is_dropped(self):
        fact = _fact("f1", "alpha fact")
        ledger = FakeLedger([], [fact])

        def search(*args, **kwargs):
            ledger.rows["facts"] = []  # another transaction deleted it
            return {"result": [self._semantic_point(fact)]}

        with mock.patch.object(memory_retrieval.ai, "embed",
                               return_value=[[0.0]]), \
                mock.patch.object(memory_retrieval.ai, "search", side_effect=search):
            out = memory_retrieval.retrieve(
                ledger, CTX, "unrelated tokens", 6)
        self.assertEqual(out, [])

    def test_limit_is_clamped_to_twenty(self):
        rows = [_fact("f%02d" % i, "alpha %d" % i) for i in range(30)]
        ledger = FakeLedger([], rows)
        with mock.patch.object(memory_retrieval.ai, "embed",
                               return_value=[[0.0]]), \
                mock.patch.object(memory_retrieval.ai, "search",
                                  return_value={"result": []}):
            out = memory_retrieval.retrieve(ledger, CTX, "alpha", 999)
        self.assertEqual(len(out), 20)


class NearDuplicateTests(unittest.TestCase):
    def test_identical_text_is_one(self):
        self.assertEqual(memory_retrieval.jaccard("alpha beta", "alpha beta"), 1.0)

    def test_disjoint_and_empty_are_zero(self):
        self.assertEqual(memory_retrieval.jaccard("alpha beta", "gamma delta"), 0.0)
        self.assertEqual(memory_retrieval.jaccard("", "alpha"), 0.0)

    def test_one_substitution_in_thirteen_tokens_meets_threshold(self):
        left = "alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima mike"
        right = "alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima november"
        score = memory_retrieval.jaccard(left, right)
        self.assertGreaterEqual(score, memory_retrieval.NEAR_DUPLICATE_THRESHOLD)
        self.assertLess(score, 1.0)

    def test_chinese_bigrams_overlap(self):
        self.assertEqual(memory_retrieval.jaccard("项目进度正常", "项目进度正常"), 1.0)
        self.assertLess(memory_retrieval.jaccard("项目进度正常", "项目风险偏高"), 0.5)


class GenerationPointerUnitTests(unittest.TestCase):
    class _Con:
        def __init__(self, rows=None, error=None):
            self.rows, self.error = rows, error

        def run(self, sql, **params):
            if self.error:
                raise self.error
            return self.rows

    def _ledger(self, con):
        class _L:
            @contextlib.contextmanager
            def _tx(inner):
                yield con
        return _L()

    def test_missing_table_or_row_falls_back_to_config(self):
        from agentone import memory_index
        fallback = memory_index.active_collection(self._ledger(self._Con(error=RuntimeError())))
        self.assertEqual(fallback, config.MEMORY_COLLECTION)
        empty = memory_index.active_collection(self._ledger(self._Con(rows=[])))
        self.assertEqual(empty, config.MEMORY_COLLECTION)

    def test_active_row_wins(self):
        from agentone import memory_index
        self.assertEqual(
            memory_index.active_collection(self._ledger(self._Con(rows=[("shadow",)]))),
            "shadow")


@unittest.skipUnless(DSN, "LEDGER_DSN not set; skipping PostgreSQL retrieval tests")
class MemoryRetrievalPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from provider import task_ledger as L
        from agentone.store import PlatformStore
        from agentone.product import ProductStore
        from agentone import capabilities
        cls.L = L
        cls.db = L.Ledger(DSN)
        L.ensure_test_database(cls.db.current_database())
        cls.db.init_schema(reset=True)
        PlatformStore(cls.db).init()
        ProductStore(cls.db).init()
        capabilities.CapabilityStore(cls.db).init()
        cls.caps = capabilities.CapabilityStore(cls.db)

    def setUp(self):
        with self.db._tx() as con:
            for table in ("memory_generations", "memory_facts",
                          "memory_fact_changes", "memory_items",
                          "memory_events", "ledger_jobs",
                          "agent_execution_events", "agent_executions",
                          "agent_turns", "session_files", "session_file_versions",
                          "agent_sessions", "agent_service_revisions",
                          "agent_deployments", "agent_publications",
                          "agent_versions", "agent_drafts", "platform_agents"):
                con.run("DELETE FROM %s" % table)
            con.run("DELETE FROM platform_users")
            con.run("INSERT INTO platform_users(id,username,token_hash,role) "
                    "VALUES('u1','u1','h1','user'),('u2','u2','h2','user')")
            con.run("""INSERT INTO memory_generations(
                           collection,state,embedding_source,activated_at)
                       VALUES(:c,'ACTIVE','bge-m3:1024',now())""",
                    c=config.MEMORY_COLLECTION)

    def _item(self, record_id, text, owner="u1", agent="g1",
              application=None, end_user=None, session=None,
              scope="long_term", instance=None, state="ACTIVE"):
        with self.db._tx() as con:
            con.run(
                """INSERT INTO memory_items(id,owner_id,application_id,
                       end_user_id,agent_id,session_id,scope,key,value,revision,
                       state,content_sha256,memory_instance_id,index_state)
                   VALUES(:i,:o,:a,:u,:g,:s,:sc,:k,:v,1,:st,:h,:m,'INDEXED')""",
                i=record_id, o=owner, a=application, u=end_user, g=agent,
                s=session, sc=scope, k="key-" + record_id, v=text,
                st=state, h=_sha(text), m=instance)

    def _fact(self, record_id, text, owner="u1", agent="g1",
              application=None, end_user=None, session=None,
              scope="long_term", instance=None, state="ACTIVE",
              expires=None, revision=1):
        with self.db._tx() as con:
            con.run(
                """INSERT INTO memory_facts(id,owner_id,application_id,
                       end_user_id,agent_id,session_id,scope,text,state,
                       extractor,content_sha256,index_state,revision,
                       memory_instance_id,expires_at)
                   VALUES(:i,:o,:a,:u,:g,:s,:sc,:t,:st,'test',:h,'INDEXED',
                          :r,:m,CASE WHEN CAST(:e AS double precision) IS NULL
                                     THEN NULL ELSE now() + make_interval(
                                         secs => CAST(:e AS double precision)) END)""",
                i=record_id, o=owner, a=application, u=end_user, g=agent,
                s=session, sc=scope, t=text, st=state, h=_sha(text),
                r=revision, m=instance, e=expires)

    def _ctx(self, **overrides):
        ctx = {"owner_id": "u1", "agent_id": "g1", "application_id": None,
               "end_user_id": None, "session_id": None,
               "memory_instance_id": None}
        ctx.update(overrides)
        return ctx

    def _ids(self, out):
        return {(row["kind"], row["id"]) for row in out}

    def test_exact_null_and_identity_dimensions_are_isolated(self):
        self._item("plain", "alpha plain")
        self._item("app", "alpha app", application="app-1")
        self._item("user", "alpha user", end_user="end-1")
        self._item("other-owner", "alpha other", owner="u2")
        self._item("other-agent", "alpha agent", agent="g2")
        self._item("instance", "alpha instance", agent="g2", instance="m-1")
        self._fact("fact-plain", "alpha fact")

        with mock.patch.object(memory_retrieval.ai, "embed",
                               side_effect=RuntimeError("offline")):
            out = memory_retrieval.retrieve(self.db, self._ctx(), "alpha")
        self.assertEqual(self._ids(out), {("item", "plain"),
                                          ("fact", "fact-plain")})

        with mock.patch.object(memory_retrieval.ai, "embed",
                               side_effect=RuntimeError("offline")):
            app_out = memory_retrieval.retrieve(
                self.db, self._ctx(application_id="app-1"), "alpha")
            user_out = memory_retrieval.retrieve(
                self.db, self._ctx(end_user_id="end-1"), "alpha")
            inst_out = memory_retrieval.retrieve(
                self.db, self._ctx(memory_instance_id="m-1"), "alpha")
        self.assertEqual(self._ids(app_out), {("item", "app")})
        self.assertEqual(self._ids(user_out), {("item", "user")})
        self.assertEqual(self._ids(inst_out), {("item", "instance")})

        with mock.patch.object(memory_retrieval.ai, "embed",
                               side_effect=RuntimeError("offline")):
            session_out = memory_retrieval.retrieve(
                self.db, self._ctx(session_id="s-1", scope_hint="session"),
                "alpha")
        self.assertEqual(session_out, [])

    def test_inactive_and_expired_rows_are_never_returned(self):
        self._fact("live", "alpha live")
        self._fact("expired", "alpha expired", expires=-60)
        self._fact("candidate", "alpha candidate", state="CANDIDATE")
        self._fact("deleted", "alpha deleted", state="DELETED")
        self._item("item-deleted", "alpha gone", state="DELETED")
        self._item("item-live", "alpha kept")

        with mock.patch.object(memory_retrieval.ai, "embed",
                               side_effect=RuntimeError("offline")):
            out = memory_retrieval.retrieve(self.db, self._ctx(), "alpha")
        self.assertEqual(self._ids(out), {("item", "item-live"),
                                          ("fact", "live")})

    def test_semantic_hits_need_pg_revision_hash_and_score(self):
        self._fact("good", "alpha good")
        self._fact("weak", "alpha weak")
        self._fact("stale", "alpha stale")
        self._fact("hash", "alpha hash")

        def point(fid, score, revision=1, sha=None):
            text = "alpha " + fid
            return {"id": fid, "score": score,
                    "payload": {"record_id": fid, "revision": revision,
                                "sha256": sha or _sha(text),
                                "owner_id": "u1"}}

        points = [point("good", .91), point("weak", .34),
                  point("stale", .95, revision=3),
                  point("hash", .95, sha="f" * 64)]
        with mock.patch.object(memory_retrieval.ai, "embed",
                               return_value=[[0.0]]), \
                mock.patch.object(memory_retrieval.ai, "search",
                                  return_value={"result": points}):
            out = memory_retrieval.retrieve(
                self.db, self._ctx(), "unrelated query", 20)
        self.assertEqual([(row["kind"], row["id"]) for row in out],
                         [("fact", "good")])
        self.assertEqual(out[0]["retrieval_sources"], ["semantic"])

    def test_concurrent_delete_after_ranking_is_dropped(self):
        # The item is ranked lexically, then a later remote call (the fact
        # vector search) deletes it.  The final rehydration must drop it.
        self._item("i1", "alpha item")

        def search(*args, **kwargs):
            must = (kwargs.get("query_filter") or {}).get("must") or []
            if any(item.get("key") == "kind" and
                   item.get("match", {}).get("value") == "fact" for item in must):
                with self.db._tx() as con:
                    con.run("UPDATE memory_items SET state='DELETED' "
                            "WHERE id='i1'")
            return {"result": []}

        with mock.patch.object(memory_retrieval.ai, "embed",
                               return_value=[[0.0]]), \
                mock.patch.object(memory_retrieval.ai, "search", side_effect=search):
            out = memory_retrieval.retrieve(self.db, self._ctx(), "alpha", 6)
        self.assertEqual(out, [])

    def test_generation_pointer_switch_and_rollback(self):
        from agentone import memory_index
        self.assertEqual(memory_index.active_collection(self.db),
                         config.MEMORY_COLLECTION)
        memory_index.register_generation(self.db, "shadow-pointer")
        memory_index.record_coverage(self.db, "shadow-pointer", 0, 0)
        memory_index.record_coverage(self.db, config.MEMORY_COLLECTION, 0, 0)
        switched = memory_index.activate_generation(self.db, "shadow-pointer")
        self.assertEqual(switched["previous"], config.MEMORY_COLLECTION)
        self.assertEqual(memory_index.active_collection(self.db), "shadow-pointer")
        states = {row["collection"]: row["state"]
                  for row in memory_index.generation_rows(self.db)}
        self.assertEqual(states["shadow-pointer"], "ACTIVE")
        self.assertEqual(states[config.MEMORY_COLLECTION], "RETIRED")
        memory_index.activate_generation(self.db, config.MEMORY_COLLECTION)
        self.assertEqual(memory_index.active_collection(self.db),
                         config.MEMORY_COLLECTION)
        with self.assertRaises(ValueError):
            memory_index.activate_generation(self.db, "not-registered")

    def test_activation_requires_fresh_complete_coverage(self):
        from agentone import memory_index
        memory_index.register_generation(self.db, "shadow-gate")
        with self.assertRaisesRegex(ValueError, "not been verified"):
            memory_index.activate_generation(self.db, "shadow-gate")
        memory_index.record_coverage(self.db, "shadow-gate", 1, 0)
        with self.assertRaisesRegex(ValueError, "incomplete"):
            memory_index.activate_generation(self.db, "shadow-gate")
        memory_index.record_coverage(self.db, "shadow-gate", 0, 0)
        self._item("gate-new", "alpha new row")
        with self.assertRaisesRegex(ValueError, "changed since verification"):
            memory_index.activate_generation(self.db, "shadow-gate")
        with self.db._tx() as con:
            con.run("DELETE FROM memory_items WHERE id='gate-new'")
        with self.db._tx() as con:
            con.run("""UPDATE memory_generations SET coverage_at=now()-interval '10 minutes'
                        WHERE collection='shadow-gate'""")
        with self.assertRaisesRegex(ValueError, "stale"):
            memory_index.activate_generation(self.db, "shadow-gate")
        forced = memory_index.activate_generation(
            self.db, "shadow-gate", force=True)
        self.assertTrue(forced["forced"])
        memory_index.activate_generation(
            self.db, config.MEMORY_COLLECTION, force=True)

    def test_deleted_generation_must_not_be_active(self):
        from agentone import memory_index
        memory_index.register_generation(self.db, "shadow-retire")
        memory_index.record_coverage(self.db, "shadow-retire", 0, 0)
        memory_index.activate_generation(self.db, "shadow-retire")
        with self.assertRaises(ValueError):
            memory_index.mark_deleted(self.db, "shadow-retire")
        memory_index.activate_generation(
            self.db, config.MEMORY_COLLECTION, force=True)
        self.assertEqual(
            memory_index.mark_deleted(self.db, "shadow-retire")["state"],
            "DELETED")
        with self.assertRaises(ValueError):
            memory_index.mark_deleted(self.db, "shadow-retire")

    def test_activation_detects_revision_drift_with_same_count(self):
        from agentone import memory_index
        self._item("drift", "alpha drift")
        memory_index.register_generation(self.db, "shadow-drift")
        memory_index.record_coverage(self.db, "shadow-drift", 1, 1)
        with self.db._tx() as con:
            con.run("""UPDATE memory_items SET value='alpha changed', revision=2,
                       content_sha256=:h WHERE id='drift'""", h="f" * 64)
        with self.assertRaisesRegex(ValueError, "changed since verification"):
            memory_index.activate_generation(self.db, "shadow-drift")

    def test_only_one_generation_can_be_active(self):
        from agentone import memory_index
        memory_index.register_generation(self.db, "shadow-unique")
        memory_index.record_coverage(self.db, "shadow-unique", 0, 0)
        memory_index.activate_generation(self.db, "shadow-unique")
        with self.assertRaises(Exception):
            with self.db._tx() as con:
                con.run("""INSERT INTO memory_generations(collection,state)
                           VALUES('another-active','ACTIVE')""")

    def test_index_writes_to_the_active_generation(self):
        from agentone import memory_index
        self._item("indexed-item", "alpha indexed")
        memory_index.register_generation(self.db, "shadow-index")
        memory_index.record_coverage(self.db, "shadow-index", 1, 1)
        memory_index.activate_generation(self.db, "shadow-index")
        with mock.patch.object(memory_index.ai, "embed",
                               return_value=[[0.0] * 4]), \
                mock.patch.object(memory_index.ai, "upsert") as up, \
                mock.patch.object(memory_index.ai, "delete") as delete:
            memory_index.index_one(self.db, "item", "indexed-item", "u1")
        self.assertEqual(up.call_args.kwargs["name"], "shadow-index")
        self.assertEqual(delete.call_args.kwargs["name"], "shadow-index")

    def test_retrieval_searches_the_active_generation(self):
        from agentone import memory_index
        self._item("search-item", "alpha search")
        memory_index.register_generation(self.db, "shadow-search")
        memory_index.record_coverage(self.db, "shadow-search", 1, 1)
        memory_index.activate_generation(self.db, "shadow-search")
        with mock.patch.object(memory_retrieval.ai, "embed",
                               return_value=[[0.0]]), \
                mock.patch.object(memory_retrieval.ai, "search",
                                  return_value={"result": []}) as search:
            memory_retrieval.retrieve(self.db, self._ctx(), "alpha")
        self.assertEqual({call.kwargs.get("name") for call in search.call_args_list},
                         {"shadow-search"})

    def test_candidate_list_flags_near_duplicate_without_merging(self):
        base = "alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima mike"
        near = "alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima november"
        self._fact("active", base, state="ACTIVE")
        self._fact("candidate", near, state="CANDIDATE")
        self._fact("exact", base, state="CANDIDATE")
        items = {row["id"]: row for row in self.caps.memory_fact_list(
            "u1", state="CANDIDATE")}
        self.assertEqual(items["candidate"]["near_duplicate_of"], "active")
        self.assertGreaterEqual(items["candidate"]["near_duplicate_score"], .85)
        self.assertEqual(items["exact"]["near_duplicate_score"], 1.0)
        # The review view never promotes, merges or mutates the candidate.
        with self.db._tx() as con:
            states = [tuple(r) for r in con.run(
                "SELECT id,state FROM memory_facts ORDER BY id")]
        self.assertEqual(states, [("active", "ACTIVE"), ("candidate", "CANDIDATE"),
                                  ("exact", "CANDIDATE")])

    def test_near_duplicate_is_scope_exact(self):
        base = "alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima mike"
        near = "alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima november"
        self._fact("active-app", base, state="ACTIVE", application="app-1")
        self._fact("candidate", near, state="CANDIDATE")
        items = self.caps.memory_fact_list("u1", state="CANDIDATE")
        self.assertNotIn("near_duplicate_of", items[0])

    def test_explicit_update_does_not_flag_its_superseded_fact(self):
        base = "alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima mike"
        near = "alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima november"
        self._fact("active", base, state="ACTIVE")
        self._fact("candidate", near, state="CANDIDATE")
        with self.db._tx() as con:
            con.run("UPDATE memory_facts SET supersedes='active' WHERE id='candidate'")
        items = self.caps.memory_fact_list("u1", state="CANDIDATE")
        self.assertNotIn("near_duplicate_of", items[0])

    def test_generation_switch_waits_for_memory_writers(self):
        from agentone import memory_index
        memory_index.register_generation(self.db, "shadow-lock")
        memory_index.record_coverage(self.db, "shadow-lock", 0, 0)
        holder = self.db._connect()
        holder.run("BEGIN")
        holder.run("SELECT pg_advisory_xact_lock_shared(hashtext('agentone-memory-write'))")
        out = {}

        def switch():
            try:
                out["value"] = memory_index.activate_generation(
                    self.db, "shadow-lock")
            except Exception as exc:  # pragma: no cover - assertion path
                out["error"] = exc

        thread = threading.Thread(target=switch)
        thread.start()
        thread.join(0.6)
        self.assertTrue(thread.is_alive(), "activation did not wait for writers")
        holder.run("ROLLBACK")
        holder.close()
        thread.join(10)
        self.assertIn("value", out)
        memory_index.activate_generation(
            self.db, config.MEMORY_COLLECTION, force=True)

    def test_memory_write_waits_for_generation_switch(self):
        from agentone import memory_index
        holder = self.db._connect()
        holder.run("BEGIN")
        holder.run("SELECT pg_advisory_xact_lock(hashtext('agentone-memory-write'))")
        out = {}

        def put():
            try:
                out["value"] = self.caps.memory_put(
                    self._ctx(), "long_term", "lock_probe", "v")
            except Exception as exc:  # pragma: no cover - assertion path
                out["error"] = exc

        thread = threading.Thread(target=put)
        thread.start()
        thread.join(0.6)
        self.assertTrue(thread.is_alive(), "write did not wait for the switch")
        holder.run("ROLLBACK")
        holder.close()
        thread.join(10)
        self.assertIn("value", out)

    def test_capability_memory_context_validates_scope(self):
        from agentone import capabilities
        with self.assertRaises(capabilities.CapabilityError):
            self.caps.memory_context({"owner_id": "u1", "agent_id": ""}, "q")
        with self.assertRaises(capabilities.CapabilityError):
            self.caps._memory_scope({"owner_id": "u1", "agent_id": "g1"},
                                    "session")
        self.assertEqual(
            self.caps.memory_context({"owner_id": "u1", "agent_id": "g1"}, ""), [])

    def test_session_candidate_defaults_to_seven_day_ttl(self):
        from agentone import memory_engine
        store = memory_engine.PgFactStore(
            self.db, scope={"owner_id": "u1", "agent_id": "g1",
                            "session_id": "s-1", "scope": "session"},
            collection="test-memory")
        with mock.patch.object(memory_engine.ai, "upsert") as upsert:
            store.insert([[0.0] * 4], [{"data": "alpha session", "hash":
                                        _sha("alpha session")}], ["cand-1"])
        upsert.assert_called_once()
        with self.db._tx() as con:
            expires, state, scope = con.run(
                """SELECT expires_at, state, scope FROM memory_facts
                    WHERE id='cand-1'""")[0]
            delta = con.run(
                """SELECT EXTRACT(EPOCH FROM expires_at - created_at)
                    FROM memory_facts WHERE id='cand-1'""")[0][0]
        self.assertEqual(state, "CANDIDATE")
        self.assertEqual(scope, "session")
        self.assertIsNotNone(expires)
        self.assertAlmostEqual(float(delta), 7 * 86400, delta=5)

    def test_long_term_candidate_has_no_default_ttl(self):
        from agentone import memory_engine
        store = memory_engine.PgFactStore(
            self.db, scope={"owner_id": "u1", "agent_id": "g1",
                            "scope": "long_term"},
            collection="test-memory")
        with mock.patch.object(memory_engine.ai, "upsert"):
            store.insert([[0.0] * 4], [{"data": "alpha long", "hash":
                                        _sha("alpha long")}], ["cand-2"])
        with self.db._tx() as con:
            expires = con.run(
                "SELECT expires_at FROM memory_facts WHERE id='cand-2'")[0][0]
        self.assertIsNone(expires)

    def test_updating_a_session_fact_creates_candidate_with_ttl(self):
        from agentone import memory_engine
        self._fact("old-session", "alpha old", session="s-1",
                   scope="session", state="ACTIVE")
        store = memory_engine.PgFactStore(
            self.db, scope={"owner_id": "u1", "agent_id": "g1",
                            "session_id": "s-1", "scope": "session"},
            collection="test-memory")
        with mock.patch.object(memory_engine.ai, "upsert"):
            store.update("old-session", vector=[0.0] * 4,
                         payload={"data": "alpha new"})
        with self.db._tx() as con:
            new_id = con.run(
                """SELECT id,supersedes,expires_at FROM memory_facts
                    WHERE id<>'old-session'""")[0]
            old_state, old_expires = con.run(
                """SELECT state,expires_at FROM memory_facts
                    WHERE id='old-session'""")[0]
        self.assertEqual(new_id[1], "old-session")
        self.assertIsNotNone(new_id[2])
        self.assertEqual(old_state, "ACTIVE")
        self.assertIsNone(old_expires)

    def test_existing_deadlines_are_not_rewritten(self):
        from agentone import memory_engine
        self._fact("kept", "alpha kept", state="ACTIVE")
        store = memory_engine.PgFactStore(
            self.db, scope={"owner_id": "u1", "agent_id": "g1",
                            "session_id": "s-1", "scope": "session"},
            collection="test-memory")
        with mock.patch.object(memory_engine.ai, "upsert"):
            store.insert([[0.0] * 4], [{"data": "alpha new", "hash":
                                        _sha("alpha new")}], ["cand-3"])
        with self.db._tx() as con:
            self.assertIsNone(con.run(
                "SELECT expires_at FROM memory_facts WHERE id='kept'")[0][0])


if __name__ == "__main__":
    unittest.main()
