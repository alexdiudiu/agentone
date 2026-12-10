"""PostgreSQL checks for v59 release tickets and rollback.

Requires LEDGER_DSN pointing at a dedicated ``*_test`` database.
"""
import os
import unittest
import uuid
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

from unittest import mock

from agentone.product import ProductError, ProductStore
from agentone.store import PlatformStore, token_hash
from provider.task_ledger import Ledger, ensure_test_database

DSN = os.environ.get("LEDGER_DSN")


class RollbackBindingTests(unittest.TestCase):
    """Local contract checks; PostgreSQL transaction checks are below."""

    def test_switch_rejects_stale_generation_before_writing(self):
        ledger = mock.Mock()
        @contextmanager
        def tx():
            yield ledger
        ledger._tx = tx
        ledger.run.return_value = [(3, 'version', 'agent')]
        product = ProductStore(ledger)
        with mock.patch('agentone.product.lock_owner'), mock.patch(
                'agentone.product.require_active'):
            with self.assertRaisesRegex(ProductError, 'deployment changed'):
                product.switch_deployment('owner', 'service', 'publication',
                                          expected_generation=2)
        self.assertEqual(ledger.run.call_count, 1)

    def test_release_rejects_stale_generation_before_creating_ticket(self):
        ledger = mock.Mock()
        @contextmanager
        def tx():
            yield ledger
        ledger._tx = tx
        ledger.run.return_value = [(3,)]
        product = ProductStore(ledger)
        with mock.patch('agentone.product.lock_owner'):
            with self.assertRaisesRegex(ProductError, 'deployment changed'):
                product.release('owner', 'service', 'publication', expected_generation=2)
        self.assertEqual(ledger.run.call_count, 1)

    def test_rollback_passes_snapshot_bindings_including_explicit_null(self):
        # The rollback SELECT now restores the full revision snapshot:
        # 0 publication_id, 1 generation, 2 model_connection_id,
        # 3 memory_instance_id, 4 memory_policy, 5 capability_bindings,
        # 6 source_type, 7 runtime_config, 8 backup_model_connection_id.
        for model, memory in (("old-model", "old-memory"), (None, None)):
            with self.subTest(model=model, memory=memory):
                ledger = mock.Mock()
                @contextmanager
                def tx():
                    yield ledger
                ledger._tx = tx
                ledger.run.return_value = [
                    ("old-publication", 1, model, memory,
                     {"namespace": "owner"}, {"tool_version_ids": []},
                     "harness", {"runtime_kind": "container"}, None)]
                product = ProductStore(ledger)
                with mock.patch.object(product, 'get_deployment', return_value={
                        'state': 'ACTIVE', 'generation': 2}), mock.patch.object(
                        product, 'release', return_value={}) as release:
                    product.rollback('owner', 'service', actor_id='actor')
                self.assertEqual(release.call_args.kwargs['model_connection_id'], model)
                self.assertEqual(release.call_args.kwargs['memory_instance_id'], memory)
                self.assertEqual(release.call_args.kwargs['expected_generation'], 2)
                self.assertEqual(release.call_args.kwargs['action'], 'ROLLBACK')
                # v64.3 F04: the full revision snapshot is forwarded, and
                # explicit nulls (model/memory unbind) stay null.
                self.assertEqual(release.call_args.kwargs['memory_policy'],
                                 {"namespace": "owner"})
                self.assertEqual(release.call_args.kwargs['source_type'], "harness")
                self.assertEqual(release.call_args.kwargs['runtime_config'],
                                 {"runtime_kind": "container"})
                self.assertIsNone(release.call_args.kwargs['backup_model_connection_id'])


@unittest.skipUnless(DSN, "LEDGER_DSN not set; skipping release ticket tests")
class ReleaseTicketTests(unittest.TestCase):
    def setUp(self):
        self.db = Ledger(DSN)
        ensure_test_database(self.db.current_database())
        self.db.init_schema()
        self.store = PlatformStore(self.db)
        self.store.init()
        self.product = ProductStore(self.db)
        self.product.init()
        self.owner = self._user("release")
        self.other = self._user("release-other")
        self.agent = self.store.create_agent(
            self.owner, "release-agent-" + uuid.uuid4().hex[:8],
            "container", {})

    def tearDown(self):
        with self.db._tx() as con:
            for owner in (self.owner, self.other):
                con.run("DELETE FROM release_tickets WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM agent_service_revisions WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM agent_identities")
                con.run("DELETE FROM agent_deployments WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM agent_publications WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM agent_versions WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM memory_instances WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM model_connections WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM platform_agents WHERE user_id=:o", o=owner)
                con.run("DELETE FROM tenant_members WHERE user_id=:o", o=owner)
                con.run("DELETE FROM platform_users WHERE id=:o", o=owner)

    def _user(self, prefix):
        name = "%s-%s" % (prefix, uuid.uuid4().hex[:10])
        return self.store.create_user(name, token_hash(name), "user")

    def _version(self, prompt):
        return self.product.create_version(
            self.owner, self.agent, "configured", "container", prompt)

    def _service(self):
        first = self._version("v1")
        publication = self.product.publish(self.owner, self.agent, first["id"])
        deployment = self.product.deploy(
            self.owner, self.agent, publication["id"], "svc")
        return first, publication, deployment

    def test_release_then_rollback(self):
        first, _pub1, deployment = self._service()
        second = self._version("v2")
        pub2 = self.product.publish(self.owner, self.agent, second["id"])

        result = self.product.release(
            self.owner, deployment["id"], pub2["id"],
            actor_id=self.owner, reason="release v2")
        self.assertEqual(result["action"], "RELEASE")
        self.assertEqual(result["state"], "SUCCEEDED")
        self.assertEqual(result["generation"], 2)
        self.assertTrue(result.get("release_id"))
        ticket = self.product.get_release(
            self.owner, result["release_id"])
        self.assertEqual(ticket["target_version_id"], second["id"])
        self.assertEqual(ticket["target_version_seq"], second["seq"])
        self.assertEqual(ticket["revision_generation"], 2)
        self.assertEqual(ticket["state"], "SUCCEEDED")
        self.assertEqual(ticket["reason"], "release v2")

        rolled = self.product.rollback(
            self.owner, deployment["id"], actor_id=self.owner)
        self.assertEqual(rolled["action"], "ROLLBACK")
        self.assertEqual(rolled["version_id"], first["id"])
        self.assertEqual(rolled["generation"], 3)
        current = self.product.get_deployment(self.owner, deployment["id"])
        self.assertEqual(current["active_version_id"], first["id"])
        self.assertEqual(current["generation"], 3)

        tickets = self.product.list_releases(
            self.owner, deployment["id"])
        self.assertEqual(len(tickets), 2)
        self.assertEqual(tickets[0]["action"], "ROLLBACK")
        self.assertEqual(tickets[0]["revision_generation"], 3)
        self.assertEqual(tickets[1]["action"], "RELEASE")
        revisions = self.product.list_service_revisions(
            self.owner, deployment["id"])
        self.assertEqual(revisions[0]["action"], "ROLLBACK")
        self.assertEqual(revisions[0]["version_id"], first["id"])

    def test_failed_release_keeps_ticket_and_deployment(self):
        _first, _pub1, deployment = self._service()
        second = self._version("v2")
        pub2 = self.product.publish(self.owner, self.agent, second["id"])
        with mock.patch.object(
                self.product, "switch_deployment",
                side_effect=ProductError("switch failed")):
            with self.assertRaises(ProductError):
                self.product.release(
                    self.owner, deployment["id"], pub2["id"],
                    actor_id=self.owner, reason="will fail")
        tickets = self.product.list_releases(
            self.owner, deployment["id"])
        self.assertEqual(len(tickets), 1)
        self.assertEqual(tickets[0]["state"], "FAILED")
        self.assertIn("switch failed", tickets[0]["error"])
        current = self.product.get_deployment(self.owner, deployment["id"])
        self.assertEqual(current["generation"], 1)

    def test_rollback_requires_previous_revision(self):
        _first, _pub1, deployment = self._service()
        with self.assertRaises(ProductError):
            self.product.rollback(
                self.owner, deployment["id"], actor_id=self.owner)

    def test_rollback_restores_memory_binding_and_explicit_unbound_state(self):
        _first, pub1, deployment = self._service()
        memory = self.product.create_memory_instance(self.owner, 'old-memory', 'explicit')
        self.product.release(self.owner, deployment['id'], pub1['id'],
                             memory_instance_id=memory['id'])
        # r3 restores r1's explicit NULL instead of inheriting r2's memory.
        rolled = self.product.rollback(self.owner, deployment['id'])
        self.assertIsNone(rolled['memory_instance_id'])
        # r4 restores r2's memory reference.
        rolled = self.product.rollback(self.owner, deployment['id'])
        self.assertEqual(rolled['memory_instance_id'], memory['id'])

    def test_rollback_restores_model_reference_including_unbound(self):
        from cryptography.fernet import Fernet
        from agentone import config, model_gateway
        _first, pub, deployment = self._service()
        with mock.patch.multiple(config, MODEL_KEK=Fernet.generate_key().decode(),
                                 MODEL_ALLOWED_ORIGINS=('https://model.example',)):
            model = model_gateway.create(self.db, self.owner, 'rollback-model',
                'anthropic', 'https://model.example/v1', 'test-model', 'test-placeholder')
        self.product.release(self.owner, deployment['id'], pub['id'], model_connection_id=model['id'])
        self.assertIsNone(self.product.rollback(self.owner, deployment['id'])['model_connection_id'])
        self.assertEqual(self.product.rollback(self.owner, deployment['id'])['model_connection_id'], model['id'])

    def test_release_rejects_intervening_switch(self):
        _first, pub1, deployment = self._service()
        switch = self.product.switch_deployment
        def racing_switch(*args, **kwargs):
            switch(self.owner, deployment['id'], pub1['id'])
            return switch(*args, **kwargs)
        with mock.patch.object(self.product, 'switch_deployment', side_effect=racing_switch):
            with self.assertRaisesRegex(ProductError, 'deployment changed'):
                self.product.release(self.owner, deployment['id'], pub1['id'])
        self.assertEqual(self.product.get_deployment(self.owner, deployment['id'])['generation'], 2)
        self.assertEqual(self.product.list_releases(self.owner, deployment['id'])[0]['state'], 'FAILED')

    def test_stale_rollback_snapshot_is_rejected_before_ticket_creation(self):
        _first, pub1, deployment = self._service()
        self.product.release(self.owner, deployment['id'], pub1['id'])
        with self.assertRaisesRegex(ProductError, 'deployment changed'):
            self.product.release(self.owner, deployment['id'], pub1['id'],
                                 action='ROLLBACK', expected_generation=1)
        self.assertEqual(len(self.product.list_releases(self.owner, deployment['id'])), 1)

    def test_release_is_owner_scoped(self):
        _first, pub1, deployment = self._service()
        with self.assertRaises(ProductError):
            self.product.release(self.other, deployment["id"], pub1["id"])
        with self.assertRaises(ProductError):
            self.product.list_releases(self.other, deployment["id"])
        with self.assertRaises(ProductError):
            self.product.get_release(self.other, "missing")

    def _interrupted_release(self, deployment, publication):
        # BaseException models process death: the normal exception handler cannot run.
        with mock.patch.object(self.product, 'switch_deployment', side_effect=SystemExit):
            with self.assertRaises(SystemExit):
                self.product.release(self.owner, deployment['id'], publication['id'])
        return self.product.list_releases(self.owner, deployment['id'])[0]

    def test_cancel_pending_release_fences_switch_and_rejects_completed_ticket(self):
        _first,pub,dep=self._service()
        ticket=self._interrupted_release(dep,pub)
        self.assertEqual(self.product.cancel_release(self.owner,ticket['id'])['state'],'CANCELLED')
        with self.assertRaises(ProductError):
            self.product.switch_deployment(self.owner,dep['id'],pub['id'],_release_ticket_id=ticket['id'])
        done=self.product.release(self.owner,dep['id'],pub['id'])
        with self.assertRaises(ProductError):self.product.cancel_release(self.owner,done['release_id'])

    def _age_ticket(self, ticket):
        with self.db._tx() as con:
            con.run("UPDATE release_tickets SET created_at=now()-interval '20 minutes' WHERE id=:i",
                    i=ticket['id'])

    def test_recovery_fails_only_unapplied_atomic_ticket_and_fences_late_switch(self):
        _first, pub, deployment = self._service()
        ticket = self._interrupted_release(deployment, pub)
        self.assertEqual(self.product.recover_stale_releases(), {'FAILED': 0, 'UNKNOWN': 0})
        self._age_ticket(ticket)
        self.assertEqual(self.product.recover_stale_releases(), {'FAILED': 1, 'UNKNOWN': 0})
        with self.assertRaisesRegex(ProductError, 'no longer running'):
            self.product.switch_deployment(self.owner, deployment['id'], pub['id'],
                expected_generation=1, _release_ticket_id=ticket['id'])
        self.assertEqual(self.product.get_deployment(self.owner, deployment['id'])['generation'], 1)
        self.assertEqual(self.product.recover_stale_releases(), {'FAILED': 0, 'UNKNOWN': 0})

    def test_commit_then_connection_error_preserves_succeeded_ticket(self):
        _first, pub, deployment = self._service()
        switch = self.product.switch_deployment
        def lost_response(*args, **kwargs):
            switch(*args, **kwargs)
            raise ConnectionError('response lost after commit')
        with mock.patch.object(self.product, 'switch_deployment', side_effect=lost_response):
            with self.assertRaises(ConnectionError):
                self.product.release(self.owner, deployment['id'], pub['id'])
        ticket = self.product.list_releases(self.owner, deployment['id'])[0]
        self.assertEqual(ticket['state'], 'SUCCEEDED')
        self.assertEqual(ticket['revision_generation'], 2)
        self._age_ticket(ticket)
        self.assertEqual(self.product.recover_stale_releases(), {'FAILED': 0, 'UNKNOWN': 0})

    def test_legacy_stale_ticket_becomes_unknown_without_replaying(self):
        _first, pub, deployment = self._service()
        ticket = self._interrupted_release(deployment, pub)
        with self.db._tx() as con:
            con.run('UPDATE release_tickets SET recovery_protocol=0 WHERE id=:i', i=ticket['id'])
        self._age_ticket(ticket)
        self.assertEqual(self.product.recover_stale_releases(), {'FAILED': 0, 'UNKNOWN': 1})
        self.assertEqual(self.product.get_release(self.owner, ticket['id'])['state'], 'UNKNOWN')
        self.assertEqual(self.product.get_deployment(self.owner, deployment['id'])['generation'], 1)

    def test_ticket_completion_failure_rolls_back_revision_and_switch(self):
        _first, pub, deployment = self._service()
        tx = self.db._tx
        @contextmanager
        def fail_completion():
            with tx() as con:
                run = con.run
                def injected(sql, **params):
                    if "UPDATE release_tickets SET state='SUCCEEDED'" in sql:
                        raise RuntimeError('completion unavailable')
                    return run(sql, **params)
                con.run = injected
                try:
                    yield con
                finally:
                    con.run = run
        with mock.patch.object(self.db, '_tx', fail_completion):
            with self.assertRaisesRegex(RuntimeError, 'completion unavailable'):
                self.product.release(self.owner, deployment['id'], pub['id'])
        self.assertEqual(self.product.get_deployment(self.owner, deployment['id'])['generation'], 1)
        self.assertEqual(len(self.product.list_service_revisions(self.owner, deployment['id'])), 1)
        self.assertEqual(self.product.list_releases(self.owner, deployment['id'])[0]['state'], 'FAILED')

    def test_recovery_defers_while_switch_transaction_holds_owner_lock(self):
        _first, pub, deployment = self._service()
        inside, proceed = threading.Event(), threading.Event()
        switch = self.product.switch_deployment
        require_memory = self.product._require_memory_instance
        def old_ticket_switch(*args, **kwargs):
            self._age_ticket(self.product.list_releases(self.owner, deployment['id'])[0])
            return switch(*args, **kwargs)
        def pause(con, owner, instance):
            require_memory(con, owner, instance)
            inside.set()
            if not proceed.wait(10):
                raise RuntimeError('test switch gate timed out')
        with ThreadPoolExecutor(max_workers=1) as pool, mock.patch.object(
                self.product, 'switch_deployment', side_effect=old_ticket_switch), mock.patch.object(
                self.product, '_require_memory_instance', side_effect=pause):
            future = pool.submit(self.product.release, self.owner, deployment['id'], pub['id'])
            try:
                self.assertTrue(inside.wait(5))
                with self.assertLogs('agentone.product', level='ERROR'):
                    self.assertEqual(self.product.recover_stale_releases(), {'FAILED': 0, 'UNKNOWN': 0})
            finally:
                proceed.set()
            result = future.result(timeout=10)
        self.assertEqual(self.product.get_release(self.owner, result['release_id'])['state'], 'SUCCEEDED')


if __name__ == "__main__":
    unittest.main()
