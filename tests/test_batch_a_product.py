"""PostgreSQL integration checks for the Batch A product layer.

Requires LEDGER_DSN pointing at a dedicated ``*_test`` database.  Skipped when
unset, matching the existing ledger/VPC suites.
"""
import os
import unittest
import uuid

from unittest import mock

from agentone import config, model_gateway
from agentone.capabilities import CapabilityStore
from agentone.product import ProductError, ProductStore
from agentone.store import PlatformStore, token_hash
from provider.task_ledger import Ledger, ensure_test_database

DSN = os.environ.get("LEDGER_DSN")


@unittest.skipUnless(DSN, "LEDGER_DSN not set; skipping Batch A product tests")
class BatchAProductTests(unittest.TestCase):
    def setUp(self):
        self.db = Ledger(DSN)
        ensure_test_database(self.db.current_database())
        self.db.init_schema()
        self.store = PlatformStore(self.db)
        self.store.init()
        self.product = ProductStore(self.db)
        self.product.init()
        self.owner = self._user("dev")
        self.other = self._user("other")
        self.agent = self.store.create_agent(
            self.owner, "csv-analyst", "container", {})

    def tearDown(self):
        if getattr(self, "_tool_jobs", False):
            with self.db._tx() as con:
                con.run("DELETE FROM ledger_jobs WHERE tenant=:o", o=self.owner)
        if hasattr(self, "_access_app"):
            with self.db._tx() as con:
                con.run("""DELETE FROM end_user_access_tokens WHERE credential_id IN
                           (SELECT id FROM application_credentials WHERE application_id=:a)""",
                        a=self._access_app)
                con.run("DELETE FROM agent_sessions WHERE application_id=:a", a=self._access_app)
                con.run("DELETE FROM application_deployments WHERE application_id=:a", a=self._access_app)
                con.run("DELETE FROM application_credentials WHERE application_id=:a", a=self._access_app)
                con.run("DELETE FROM application_ui_profiles WHERE application_id=:a", a=self._access_app)
                con.run("DELETE FROM customer_applications WHERE id=:a", a=self._access_app)
        if hasattr(self, "_experience_app"):
            self._remove_experience_profile(self._experience_app)
        if getattr(self, "_test_memory", False):
            self._remove_test_memory()
        with self.db._tx() as con:
            for owner in (self.owner, self.other):
                con.run("""DELETE FROM agent_executions WHERE turn_id IN
                             (SELECT id FROM agent_turns WHERE owner_id=:o)""", o=owner)
                con.run("""DELETE FROM agent_turns WHERE owner_id=:o""", o=owner)
                con.run("""DELETE FROM session_file_versions WHERE session_id IN
                             (SELECT id FROM agent_sessions WHERE owner_id=:o)""", o=owner)
                con.run("""DELETE FROM session_files WHERE session_id IN
                             (SELECT id FROM agent_sessions WHERE owner_id=:o)""", o=owner)
                con.run("DELETE FROM agent_sessions WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM agent_service_revisions WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM agent_identities")
                con.run("DELETE FROM agent_deployments WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM agent_publications WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM agent_versions WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM agent_drafts WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM memory_instances WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM model_connections WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM usage_events WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM audit_events WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM platform_agents WHERE user_id=:o", o=owner)
                con.run("DELETE FROM tenant_members WHERE user_id=:o", o=owner)
                con.run("DELETE FROM platform_users WHERE id=:o", o=owner)

    # ------------------------------------------------------------- helpers
    def _user(self, prefix):
        name = "%s-%s" % (prefix, uuid.uuid4().hex[:10])
        return self.store.create_user(name, token_hash(name), "user")

    def _published(self, owner=None, agent=None, prompt="analyze", runtime="container"):
        owner = owner or self.owner
        agent = agent or self.agent
        self.product.save_draft(owner, agent, "configured", runtime,
                                system_prompt=prompt)
        version = self.product.create_version(
            owner, agent, "configured", runtime, prompt)
        publication = self.product.publish(owner, agent, version["id"])
        return version, publication

    # --------------------------------------------------------------- tests
    def test_owner_isolation_for_drafts_and_versions(self):
        self.product.save_draft(self.owner, self.agent, "configured", "container",
                                system_prompt="private prompt")
        self.assertIsNone(self.product.get_draft(self.other, self.agent))
        with self.assertRaises(ProductError):
            self.product.save_draft(self.other, self.agent, "configured",
                                    "container", system_prompt="overwrite")
        with self.assertRaises(ProductError):
            self.product.create_version(self.other, self.agent, "configured",
                                        "container", "overwrite")

    def test_browser_access_is_scoped_to_session_and_revoked_with_application_key(self):
        _, publication = self._published()
        dep = self.product.deploy(self.owner, self.agent, publication["id"], "browser")["id"]
        self._access_app = self.product.create_application(self.owner, "browser app")["id"]
        self.product.bind_application_deployment(self.owner, self._access_app, dep)
        credential = self.product.issue_application_credential(self.owner, self._access_app)
        principal = dict(self.product.application_by_token(credential["token"], dep),
                         id=dep, end_user_id="alice")
        session = self.product.create_session(self.owner, dep, application_id=self._access_app,
                                              end_user_id="alice")["id"]
        access = self.product.issue_end_user_access(principal, session)
        self.assertEqual(self.product.end_user_access(access["token"], dep)["session_id"], session)
        self.assertIsNone(self.product.end_user_access(access["token"], "other"))
        self.assertIsNone(self.product.issue_end_user_access(dict(principal, end_user_id="bob"), session))
        origin = "https://customer.example"
        self.assertIsNone(self.product.issue_end_user_access(principal, session, origin))
        self.product.save_ui_profile(self.owner, self._access_app, title="Widget",
                                     allowed_origins=[origin])
        self.assertEqual(self.product.widget_origins(self._access_app), [origin])
        widget = self.product.issue_end_user_access(principal, session, origin)
        self.assertTrue(access["token"].startswith("aou_"))
        self.assertTrue(widget["token"].startswith("aow_"))
        self.assertEqual(self.product.end_user_access(widget["token"], dep, origin)["session_id"], session)
        self.assertIsNone(self.product.end_user_access(widget["token"], dep))
        self.assertIsNone(self.product.end_user_access(widget["token"], dep, "https://other.example"))
        self.assertIsNone(self.product.end_user_access(access["token"], dep, origin))
        self.product.save_ui_profile(self.owner, self._access_app, title="Widget")
        self.assertIsNone(self.product.end_user_access(widget["token"], dep, origin))
        with self.db._tx() as con:
            con.run("UPDATE end_user_access_tokens SET expires_at=now() - interval '1 second' WHERE session_id=:s",
                    s=session)
        self.assertIsNone(self.product.end_user_access(access["token"], dep))
        access = self.product.issue_end_user_access(principal, session)
        self.product.revoke_application_credential(self.owner, self._access_app, credential["id"])
        self.assertIsNone(self.product.end_user_access(access["token"], dep))
        self.assertIsNone(self.product.issue_end_user_access(principal, session))

    def test_application_experience_profile_is_owner_scoped(self):
        app = self.product.create_application(self.owner, "experience")["id"]
        self._experience_app = app
        self.assertEqual(self.product.get_ui_profile(self.owner, app)["allowed_origins"], [])
        result = self.product.save_ui_profile(
            self.owner, app, title="Welcome", allowed_origins=["https://Example.test:443/"])
        self.assertEqual(result["title"], "Welcome")
        self.assertEqual(result["allowed_origins"], ["https://example.test"])
        self.assertIsNone(self.product.get_ui_profile(self.other, app))
        with self.assertRaises(ProductError):
            self.product.save_ui_profile(self.other, app, title="wrong owner")
        for origin in ("https://example.test/path", "https://secret@example.test", "null"):
            with self.subTest(origin=origin), self.assertRaises(ProductError):
                self.product.save_ui_profile(self.owner, app, allowed_origins=[origin])

    def _remove_experience_profile(self, app):
        with self.db._tx() as con:
            con.run("DELETE FROM application_ui_profiles WHERE application_id=:a", a=app)
            con.run("DELETE FROM customer_applications WHERE id=:a", a=app)

    def test_model_connections_are_owner_scoped_and_can_rotate_keys(self):
        local = model_gateway.create(
            self.db, self.owner, "local", "openai", config.MODEL_LOCAL_ORIGIN,
            "qwen2.5-7b", None)
        self.assertFalse(model_gateway.list_connections(self.db, self.owner)[0]["has_key"])
        self.assertEqual(model_gateway.resolve(self.db, self.owner, local["id"])["api_key"], "")
        self.assertIsNone(model_gateway.get(self.db, self.other, local["id"]))
        self.assertEqual(model_gateway.list_connections(self.db, self.other), [])
        with self.assertRaises(model_gateway.ModelGatewayError):
            model_gateway.update(self.db, self.other, local["id"], name="other")
        with mock.patch.multiple(config, MODEL_KEK="test-only-key-encryption",
                                 MODEL_ALLOWED_ORIGINS=("https://model.example",)):
            with self.assertRaisesRegex(model_gateway.ModelGatewayError, "api_key required"):
                model_gateway.update(self.db, self.owner, local["id"],
                                     base_url="https://model.example")
            updated = model_gateway.update(
                self.db, self.owner, local["id"], base_url="https://model.example",
                api_key="test-provider-key")
            self.assertTrue(updated["has_key"])
            self.assertNotIn("api_key", updated)
            self.assertEqual(model_gateway.resolve(
                self.db, self.owner, local["id"])["api_key"], "test-provider-key")
            model_gateway.update(self.db, self.owner, local["id"], state="DISABLED")
            self.assertIsNone(model_gateway.resolve(self.db, self.owner, local["id"]))
            model_gateway.delete(self.db, self.owner, local["id"])
            with self.db._tx() as con:
                stored = con.run(
                    "SELECT secret_ciphertext FROM model_connections WHERE id=:i",
                    i=local["id"])
            self.assertIsNone(stored[0][0])

    def test_model_origins_platform_managed_allowlist(self):
        model_gateway.ensure_origins(self.db)
        origins = model_gateway.list_origins(self.db)
        builtin = {o["origin"]: o for o in origins if o["builtin"]}
        self.assertEqual(set(builtin), {config.MODEL_LOCAL_ORIGIN, model_gateway.OLLAMA_ORIGIN})
        suffix = uuid.uuid4().hex[:10]
        origin = "https://api-%s.example.com" % suffix
        created = None
        conn = None
        try:
            created = model_gateway.create_origin(self.db, origin + "/v1", "测试外部来源", "admin")
            self.assertEqual(created["origin"], origin)
            self.assertFalse(created["builtin"])
            with self.assertRaisesRegex(model_gateway.ModelGatewayError, "已存在"):
                model_gateway.create_origin(self.db, origin, "重复来源", "admin")
            for bad in ("http://api.example.com", "https://127.0.0.1",
                        "https://169.254.169.254", "https://user:pass@api.example.com",
                        "https://api.example.com/chat"):
                with self.subTest(bad=bad), self.assertRaises(model_gateway.ModelGatewayError):
                    model_gateway.create_origin(self.db, bad, "bad", "admin")
            with mock.patch.multiple(config, MODEL_KEK="test-only-key-encryption",
                                     MODEL_ALLOWED_ORIGINS=()):
                conn = model_gateway.create(
                    self.db, self.owner, "ds-test", "openai", origin + "/v1",
                    "deepseek-chat", "test-placeholder-key")
                with self.assertRaisesRegex(model_gateway.ModelGatewayError, "模型来源未获平台批准"):
                    model_gateway.create(
                        self.db, self.owner, "unapproved", "openai",
                        "https://api.openai.com", "gpt-test", "test-placeholder-key")
                with self.assertRaisesRegex(model_gateway.ModelGatewayError, "引用"):
                    model_gateway.update_origin_state(self.db, created["id"], "DISABLED")
                with self.assertRaisesRegex(model_gateway.ModelGatewayError, "引用"):
                    model_gateway.delete_origin(self.db, created["id"])
                model_gateway.delete(self.db, self.owner, conn["id"])
                conn = None
                disabled = model_gateway.update_origin_state(self.db, created["id"], "DISABLED")
                self.assertEqual(disabled["state"], "DISABLED")
                active = {o["origin"] for o in model_gateway.list_origins(self.db)}
                self.assertNotIn(origin, active)
                all_origins = {o["origin"]: o for o in model_gateway.list_origins(
                    self.db, include_disabled=True, with_usage=True)}
                self.assertEqual(all_origins[origin]["connections"], 0)
                model_gateway.delete_origin(self.db, created["id"])
                created = None
            with self.assertRaisesRegex(model_gateway.ModelGatewayError, "内置"):
                model_gateway.update_origin_state(self.db, builtin[config.MODEL_LOCAL_ORIGIN]["id"], "DISABLED")
            with self.assertRaisesRegex(model_gateway.ModelGatewayError, "内置"):
                model_gateway.delete_origin(self.db, builtin[config.MODEL_LOCAL_ORIGIN]["id"])
        finally:
            if conn:
                model_gateway.delete(self.db, self.owner, conn["id"])
            if created:
                try:
                    model_gateway.delete_origin(self.db, created["id"])
                except Exception:
                    pass

    def test_service_model_is_pinned_by_session_and_owner(self):
        _, publication = self._published()
        target = config.MODEL_LOCAL_ORIGIN
        first = model_gateway.create(self.db, self.owner, "one", "openai", target, "one", None)
        second = model_gateway.create(self.db, self.owner, "two", "openai", target, "two", None)
        foreign = model_gateway.create(self.db, self.other, "foreign", "openai", target, "other", None)
        with self.assertRaisesRegex(ProductError, "active model connection not found"):
            self.product.deploy(self.owner, self.agent, publication["id"], "foreign", foreign["id"])
        dep = self.product.deploy(self.owner, self.agent, publication["id"], "one", first["id"])
        old = self.product.create_session(self.owner, dep["id"])["id"]
        self.product.switch_deployment(self.owner, dep["id"], publication["id"],
                                       model_connection_id=second["id"])
        new = self.product.create_session(self.owner, dep["id"])["id"]
        self.assertEqual(self.product.get_endpoint_session(self.owner, old)["model_connection_id"], first["id"])
        self.assertEqual(self.product.get_endpoint_session(self.owner, new)["model_connection_id"], second["id"])
        self.product.switch_deployment(self.owner, dep["id"], publication["id"], model_connection_id=None)
        cleared = self.product.create_session(self.owner, dep["id"])["id"]
        self.assertIsNone(self.product.get_endpoint_session(self.owner, cleared)["model_connection_id"])

    def test_memory_instance_registration_enforces_owner_and_engine(self):
        connection = model_gateway.create(
            self.db, self.owner, "local", "openai", config.MODEL_LOCAL_ORIGIN, "qwen", None)
        mem = self.product.create_memory_instance(self.owner, "automatic", "mem0", connection["id"])
        explicit = self.product.create_memory_instance(self.owner, "explicit", "explicit")
        self.assertEqual({m["id"] for m in self.product.list_memory_instances(self.owner)},
                         {mem["id"], explicit["id"]})
        self.assertEqual(self.product.list_memory_instances(self.other), [])
        self.assertIsNone(explicit["model_connection_id"])
        for owner, name, engine, link in [
            (self.other, "foreign", "mem0", connection["id"]),
            (self.owner, "missing", "mem0", None),
            (self.owner, "superfluous", "explicit", connection["id"]),
            (self.owner, "automatic", "explicit", None),
        ]:
            with self.subTest(name=name), self.assertRaises(ProductError):
                self.product.create_memory_instance(owner, name, engine, link)

    def test_fixed_tool_invocation_reuses_terminal_job_and_rejects_conflicts(self):
        from concurrent.futures import ThreadPoolExecutor

        from agentone.api import Handler

        handler = object.__new__(Handler)
        handler.ledger = self.db
        parent = self.db.enqueue("agent_turn", {}, tenant=self.owner)
        self._tool_jobs = True
        claimed = self.db.claim("fixture-worker", job_id=parent)
        self.db.start(parent, "fixture-worker", claimed["fence_token"])
        session = {"state": "ACTIVE", "agent_id": self.agent, "id": "session",
                   "deployment_id": "deployment"}
        handler._job_context = lambda principal: (parent, {}, session, {})
        principal = {"tenant": self.owner, "payload": {"fence": claimed["fence_token"]}}
        invocation = {"step": 1, "ordinal": 1}
        first = handler._enqueue_scoped_tool(principal, "code_tool", {"code": "first"}, invocation)
        self.assertEqual(handler._enqueue_scoped_tool(
            principal, "code_tool", {"code": "first"}, invocation), first)
        with self.assertRaisesRegex(ProductError, "different arguments"):
            handler._enqueue_scoped_tool(principal, "code_tool", {"code": "second"}, invocation)
        with self.assertRaisesRegex(ProductError, "different tool"):
            handler._enqueue_scoped_tool(principal, "browser_tool", {"url": "fixture"}, invocation)
        with self.db._tx() as con:
            con.run("UPDATE ledger_jobs SET state='FAILED' WHERE id=:i", i=first)
        self.assertEqual(handler._enqueue_scoped_tool(
            principal, "code_tool", {"code": "first"}, invocation), first)
        self.assertNotEqual(handler._enqueue_scoped_tool(
            principal, "code_tool", {"code": "first"}, {"step": 1, "ordinal": 2}), first)

        def submit_same_invocation(_):
            return handler._enqueue_scoped_tool(
                principal, "code_tool", {"code": "parallel"}, {"step": 2, "ordinal": 1})

        with ThreadPoolExecutor(max_workers=4) as pool:
            concurrent_ids = list(pool.map(submit_same_invocation, range(4)))
        self.assertEqual(len(set(concurrent_ids)), 1)

    def test_model_usage_isolated_and_grouped_by_connection_and_purpose(self):
        import time
        conn = model_gateway.create(self.db, self.owner, "counted", "openai",
                                    config.MODEL_LOCAL_ORIGIN, "model", None)["id"]
        session = {"owner_id": self.owner, "agent_id": self.agent, "id": "session"}
        started = time.monotonic()
        self.product.record_model_usage(session, "job", "inference", conn, started,
                                        {"usage": {"input_tokens": 12, "output_tokens": 5}})
        self.product.record_model_usage(session, "job", "inference", conn, started)
        self.product.record_model_usage(session, "job", "memory", conn, started,
                                        {"usage": {"input_tokens": 7, "output_tokens": 3}})
        rows = {item["source"]: item for item in self.product.model_usage(self.owner)["items"]}
        self.assertEqual(rows["inference"]["name"], "counted")
        self.assertEqual([rows["inference"][key] for key in
                          ("succeeded", "failed", "input_tokens", "output_tokens")], [1, 1, 12, 5])
        self.assertEqual(rows["memory"]["input_tokens"], 7)
        self.assertEqual(self.product.model_usage(self.other)["items"], [])

    def test_embedding_connection_is_typed_and_cannot_bind_generation(self):
        item = model_gateway.create(
            self.db, self.owner, "bge", "ollama", model_gateway.OLLAMA_ORIGIN,
            "bge-m3", None, model_kind="embedding", embedding_dimensions=1024)
        self.assertEqual(model_gateway.get(self.db, self.owner, item["id"])["embedding_dimensions"], 1024)
        self.assertIsNone(model_gateway.get(self.db, self.other, item["id"]))
        self.assertIsNone(model_gateway.resolve(self.db, self.owner, item["id"]))
        with self.assertRaises(ProductError):
            self.product.create_memory_instance(self.owner, "wrong", "mem0", item["id"])
        _, publication = self._published()
        with self.assertRaises(ProductError):
            self.product.deploy(self.owner, self.agent, publication["id"], "wrong", item["id"])

    def test_connection_delete_requires_releasing_live_bindings(self):
        _, pub = self._published()
        connection = model_gateway.create(
            self.db, self.owner, "old", "openai", config.MODEL_LOCAL_ORIGIN, "qwen", None)["id"]
        replacement = model_gateway.create(
            self.db, self.owner, "new", "openai", config.MODEL_LOCAL_ORIGIN, "qwen", None)["id"]
        memory = self.product.create_memory_instance(self.owner, "test", "mem0", connection)["id"]
        dep = self.product.deploy(self.owner, self.agent, pub["id"], "service",
                                  model_connection_id=connection, memory_instance_id=memory)["id"]
        session = self.product.create_session(self.owner, dep)["id"]
        with self.assertRaises(model_gateway.ModelConnectionInUse):
            model_gateway.delete(self.db, self.owner, connection)
        self.product.bind_memory_model(self.owner, memory, None)
        self.assertIsNone(self.product.get_endpoint_session(self.owner, session)
                          ["memory_instance"]["model_connection_id"])
        with self.assertRaises(ProductError):
            self.product.bind_memory_model(self.other, memory, None)
        self.product.bind_memory_model(self.owner, memory, replacement)
        self.product.switch_deployment(self.owner, dep, pub["id"], model_connection_id=replacement)
        with self.assertRaises(model_gateway.ModelConnectionInUse):
            model_gateway.delete(self.db, self.owner, connection)
        self.assertTrue(self.product.close_session(self.owner, session))
        self.assertEqual(model_gateway.delete(self.db, self.owner, connection)["state"], "DELETED")
        new = self.product.create_session(self.owner, dep)["id"]
        self.assertEqual(self.product.get_endpoint_session(self.owner, new)
                         ["memory_instance"]["model_connection_id"], replacement)
        self.assertEqual(self.product.get_endpoint_session(self.owner, new)["model_connection_id"], replacement)
        with self.assertRaises(model_gateway.ModelGatewayError):
            model_gateway.update(self.db, self.owner, replacement, state="DELETED")

    def test_memory_namespaces_and_revision_pinning(self):
        _, publication = self._published()
        one = self.product.create_memory_instance(self.owner, "one", "explicit")["id"]
        two = self.product.create_memory_instance(self.owner, "two", "explicit")["id"]
        foreign = self.product.create_memory_instance(self.other, "foreign", "explicit")["id"]
        with self.assertRaisesRegex(ProductError, "memory instance not found"):
            self.product.deploy(self.owner, self.agent, publication["id"], "foreign",
                                memory_instance_id=foreign)
        dep = self.product.deploy(self.owner, self.agent, publication["id"], "svc", memory_instance_id=one)
        old = self.product.create_session(self.owner, dep["id"])["id"]
        self.product.switch_deployment(self.owner, dep["id"], publication["id"], memory_instance_id=two)
        new = self.product.create_session(self.owner, dep["id"])["id"]
        self.assertEqual(self.product.get_endpoint_session(self.owner, old)["memory_instance_id"], one)
        self.assertEqual(self.product.get_endpoint_session(self.owner, new)["memory_instance_id"], two)
        store = CapabilityStore(self.db)
        store.init()
        scope = {"owner_id": self.owner, "agent_id": self.agent, "memory_instance_id": one,
                 "application_id": "app-one", "end_user_id": "alice"}
        self._test_memory = True
        store.memory_put(scope, "long_term", "key", "first")
        store.memory_put(dict(scope, memory_instance_id=two), "long_term", "key", "second")
        self.assertEqual(store.memory_get(scope, "long_term", "key")["value"], "first")
        self.assertEqual(store.memory_get(dict(scope, agent_id="another"), "long_term", "key")["value"], "first")
        self.assertEqual(store.memory_get(dict(scope, memory_instance_id=two), "long_term", "key")["value"], "second")
        for isolated in (dict(scope, memory_instance_id=None), dict(scope, end_user_id="bob"),
                         dict(scope, application_id="app-two")):
            self.assertIsNone(store.memory_get(isolated, "long_term", "key"))

    def _remove_test_memory(self):
        with self.db._tx() as con:
            con.run("DELETE FROM memory_items WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM ledger_jobs WHERE tenant=:o", o=self.owner)

    def test_session_is_pinned_when_deployment_switches(self):
        v1, p1 = self._published()
        dep = self.product.deploy(self.owner, self.agent, p1["id"], "service")
        first = self.product.create_session(self.owner, dep["id"], "first")
        self.assertEqual(first["version_id"], v1["id"])

        v2, p2 = self._published(prompt="analyze v2")
        self.assertEqual(self.product.switch_deployment(
            self.owner, dep["id"], p2["id"])["version_id"], v2["id"])
        second = self.product.create_session(self.owner, dep["id"], "second")
        self.assertEqual(second["version_id"], v2["id"])
        self.assertEqual(self.product.get_session(
            self.owner, first["id"])["version_id"], v1["id"])

    def test_turn_is_serial_and_terminal_state_sticks(self):
        _, pub = self._published()
        dep = self.product.deploy(self.owner, self.agent, pub["id"], "service")
        session = self.product.create_session(self.owner, dep["id"])
        first = self.product.create_turn(self.owner, session["id"], "first")
        with self.assertRaises(ProductError):
            self.product.create_turn(self.owner, session["id"], "second")
        self.assertEqual(len(self.product.active_turns(
            self.owner, session["id"])), 1)
        self.assertTrue(self.product.finish_turn(first["id"], "SUCCEEDED",
                                                 assistant_message="ok"))
        self.assertFalse(self.product.finish_turn(first["id"], "FAILED"))
        self.assertEqual(
            self.product.get_turn(first["id"])["assistant_message"], "ok")
        self.assertEqual(self.product.active_turns(
            self.owner, session["id"]), [])

    def test_workspace_is_owner_scoped_and_versioned(self):
        _, pub = self._published()
        dep = self.product.deploy(self.owner, self.agent, pub["id"], "service")
        session = self.product.create_session(self.owner, dep["id"])
        first = self.product.commit_file(self.owner, session["id"], "report.md",
                                         b"# report\n", artifact=True)
        self.assertEqual(first["version"], 1)
        same = self.product.commit_file(self.owner, session["id"], "report.md",
                                        b"# report\n", artifact=True)
        self.assertTrue(same.get("unchanged"))
        second = self.product.commit_file(self.owner, session["id"], "report.md",
                                          b"# report v2\n", artifact=True)
        self.assertEqual(second["version"], 2)
        versions = self.product.list_file_versions(
            self.owner, session["id"], "report.md")
        self.assertEqual([item["version"] for item in versions], [2, 1])
        self.assertEqual(self.product.file_version(
            self.owner, session["id"], "report.md", 1)["bytes"], 9)
        self.assertTrue(self.product.file(self.owner, session["id"], "report.md"))
        self.assertIsNone(self.product.file(self.other, session["id"], "report.md"))
        self.assertEqual(self.product.list_files(self.other, session["id"]), [])
        self.assertTrue(self.product.delete_file(self.owner, session["id"], "report.md"))
        self.assertEqual(self.product.list_files(self.owner, session["id"]), [])
        self.assertEqual(len(self.product.list_file_versions(
            self.owner, session["id"], "report.md")), 2)

    def test_endpoint_token_is_hashed_and_scoped(self):
        _, pub = self._published()
        dep = self.product.deploy(self.owner, self.agent, pub["id"], "service")
        self.assertTrue(dep["endpoint_token"])
        self.assertIsNotNone(self.product.deployment_by_token(
            dep["id"], dep["endpoint_token"]))
        self.assertIsNone(self.product.deployment_by_token(
            dep["id"], "not-the-token"))

    def test_step_evidence_is_atomic_replayable_and_owner_scoped(self):
        from concurrent.futures import ThreadPoolExecutor

        version, publication = self._published()
        deployment = self.product.deploy(self.owner, self.agent, publication["id"], "service")
        session = self.product.create_session(self.owner, deployment["id"])
        turn = self.product.create_turn(self.owner, session["id"], "hello")
        job_id = self.db.enqueue("agent_turn", {}, tenant=self.owner)
        self._tool_jobs = True
        self.product.attach_turn_job(turn["id"], job_id)
        self.product.create_execution(turn, job_id, "container", version["id"])
        self.product.start_turn(turn["id"], job_id)
        try:
            def report(_):
                return self.product.record_step(self.owner, job_id, turn["id"], 1,
                                                "model", (12, 9), "tool_use",
                                                [("code_run", "OK", 17)])

            with ThreadPoolExecutor(max_workers=4) as pool:
                self.assertTrue(all(pool.map(report, range(4))))
            trace = self.product.turn_steps(self.owner, turn["id"])
            self.assertEqual([item["input_tokens"] for item in trace["steps"]], [12])
            self.assertEqual([item["tool"] for item in trace["tools"]], ["code_run"])
            self.assertIsNone(self.product.turn_steps(self.other, turn["id"]))
            self.product.finish_turn(turn["id"], "CANCELLED")
            self.assertFalse(report(None))
        finally:
            with self.db._tx() as con:
                con.run("DELETE FROM agent_tool_calls WHERE turn_id=:t", t=turn["id"])
                con.run("DELETE FROM agent_steps WHERE turn_id=:t", t=turn["id"])

    def test_model_budget_reservation_is_atomic_and_stops_at_terminal_turn(self):
        from concurrent.futures import ThreadPoolExecutor

        version, publication = self._published()
        deployment = self.product.deploy(self.owner, self.agent, publication["id"], "service")
        session = self.product.create_session(self.owner, deployment["id"])
        turn = self.product.create_turn(self.owner, session["id"], "hello")
        job_id = str(uuid.uuid4())
        self.product.attach_turn_job(turn["id"], job_id)
        self.product.create_execution(turn, job_id, "container", version["id"])
        self.assertFalse(self.product.reserve_model_call(job_id, 2))
        self.product.start_turn(turn["id"], job_id)
        with ThreadPoolExecutor(max_workers=4) as pool:
            admitted = list(pool.map(lambda _: self.product.reserve_model_call(job_id, 2), range(4)))
        self.assertEqual(sum(admitted), 2)
        self.assertEqual(self.product.execution_by_job(job_id)["model_calls"], 2)
        self.product.finish_turn(turn["id"], "CANCELLED")
        self.assertFalse(self.product.reserve_model_call(job_id, 3))

    def test_execution_is_idempotent_per_job(self):
        v, pub = self._published()
        dep = self.product.deploy(self.owner, self.agent, pub["id"], "service")
        session = self.product.create_session(self.owner, dep["id"])
        turn = self.product.create_turn(self.owner, session["id"], "hello")
        first = self.product.create_execution(turn, "job-1", "container", v["id"])
        second = self.product.create_execution(turn, "job-1", "container", v["id"])
        self.assertEqual(first, second)
        self.assertEqual(self.product.execution_by_job("job-1")["turn_id"],
                         turn["id"])
        self.product.update_execution("job-1", model_calls=1, input_tokens=3,
                                      output_tokens=5)
        execution = self.product.execution_by_job("job-1")
        self.assertEqual((execution["model_calls"], execution["input_tokens"],
                          execution["output_tokens"]), (1, 3, 5))
