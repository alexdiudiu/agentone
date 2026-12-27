"""v59 governance contracts: local failure taxonomy and isolated PostgreSQL flows."""
import os
import unittest
from unittest import mock

from agentone import config, model_gateway
from agentone.capabilities import CapabilityStore
from agentone.governance import GovernanceStore, failure_explanation
from agentone.product import ProductError
from tests import test_release_tickets_pg as release_module


class FailureTaxonomyTests(unittest.TestCase):
    def test_six_sources_and_termination_are_independent(self):
        for source,message in [('INPUT','invalid input'),('AGENT','SyntaxError'),('MODEL','model provider timeout'),
                               ('MODEL','RuntimeError: model tool arguments invalid'),
                               ('TOOL','MCP timeout'),('POLICY','permission denied'),('SUPPLY','ImagePullBackOff'),
                               ('POLICY','Loop approval rejected')]:
            self.assertEqual(failure_explanation('FAILED',message)['source'],source)
        self.assertEqual(failure_explanation('FAILED','model provider timeout')['termination'],'TIMEOUT')
        self.assertIsNone(failure_explanation('CANCELLED','cancelled')['source'])
        self.assertTrue(failure_explanation('FAILED','something happened')['needs_review'])


@unittest.skipUnless(os.environ.get('LEDGER_DSN'),'isolated PostgreSQL DSN required')
class GovernanceTests(unittest.TestCase):
    _user=release_module.ReleaseTicketTests._user
    _version=release_module.ReleaseTicketTests._version
    _service=release_module.ReleaseTicketTests._service

    def setUp(self):
        release_module.ReleaseTicketTests.setUp(self)
        CapabilityStore(self.db).init()
        self.governance=GovernanceStore(self.product)

    def tearDown(self):
        with self.db._tx() as con:
            for owner in (self.owner,self.other):
                con.run('DELETE FROM agent_executions WHERE turn_id IN (SELECT id FROM agent_turns WHERE owner_id=:o)',o=owner)
                con.run('DELETE FROM agent_turns WHERE owner_id=:o',o=owner)
                con.run('DELETE FROM agent_sessions WHERE owner_id=:o',o=owner)
                con.run('DELETE FROM service_candidates WHERE owner_id=:o',o=owner)
                con.run('DELETE FROM agent_drafts WHERE owner_id=:o',o=owner)
        release_module.ReleaseTicketTests.tearDown(self)

    def _model(self,name):
        from cryptography.fernet import Fernet
        with mock.patch.multiple(config,MODEL_KEK=Fernet.generate_key().decode(),MODEL_ALLOWED_ORIGINS=('https://model.example',)):
            return model_gateway.create(self.db,self.owner,name,'anthropic','https://model.example/v1','test-model','test-placeholder')['id']

    def test_candidate_has_separate_identity_session_and_model_without_changing_online(self):
        first,_pub,dep=self._service()
        candidate=self.governance.save_candidate(self.owner,dep['id'],first['id'],self._model('test'),0)
        result=self.governance.debug_candidate(self.owner,dep['id'])
        session=self.product.get_endpoint_session(self.owner,result['session_id'])
        self.assertNotEqual(session['agent_id'],self.agent)
        self.assertEqual(session['model_connection_id'],candidate['model_connection_id'])
        version=self.product.get_version(self.owner,session['version_id'])
        self.assertFalse(version['capabilities']['memory']['long_term'])
        self.assertFalse(version['capabilities']['tools']['browser'])
        self.assertFalse(version['capabilities'].get('mcp_external'))
        self.assertEqual(self.product.get_deployment(self.owner,dep['id'])['generation'],1)
        self.assertIsNone(self.product.deployment_by_token(result['deployment_id'],'not-a-token'))
        self.assertNotIn(candidate['shadow_agent_id'],[a['id'] for a in self.store.list_agents(self.owner)])

    def test_candidate_stale_edits_and_production_model_reuse_are_rejected(self):
        first,pub,dep=self._service()
        online=self._model('online');test=self._model('test')
        self.product.release(self.owner,dep['id'],pub['id'],model_connection_id=online)
        with self.assertRaises(ProductError):
            self.governance.save_candidate(self.owner,dep['id'],first['id'],online,0)
        self.governance.save_candidate(self.owner,dep['id'],first['id'],test,0)
        with self.assertRaises(ProductError):
            self.governance.save_candidate(self.owner,dep['id'],first['id'],test,0)
        with self.assertRaises(ProductError):
            self.governance.candidate(self.other,dep['id'])

    def test_promote_preserves_online_bindings_and_old_sessions(self):
        first,pub,dep=self._service()
        online=self._model('online');test=self._model('test')
        self.product.release(self.owner,dep['id'],pub['id'],model_connection_id=online)
        old=self.product.create_session(self.owner,dep['id'])
        second=self._version('v2')
        candidate=self.governance.save_candidate(self.owner,dep['id'],second['id'],test,0)
        report=self.governance.preflight(self.owner,dep['id'],version_id=second['id'])
        self.assertTrue(report['allowed']);self.assertTrue(report['diff'])
        result=self.governance.promote(self.owner,dep['id'],candidate['revision'],2)
        self.assertEqual(result['model_connection_id'],online)
        self.assertEqual(result['version_id'],second['id'])
        self.assertEqual(self.product.get_session(self.owner,old['id'])['version_id'],first['id'])
        self.assertEqual(self.product.get_session(self.owner,self.product.create_session(self.owner,dep['id'])['id'])['version_id'],second['id'])

    def test_preflight_and_actual_switch_both_reject_revoked_model(self):
        _first,pub,dep=self._service()
        model=self._model('revoked')
        with self.db._tx() as con:
            con.run("UPDATE model_connections SET state='OFFLINE' WHERE id=:i",i=model)
        self.assertFalse(self.governance.preflight(self.owner,dep['id'],pub['id'],model_connection_id=model)['allowed'])
        with self.assertRaises(ProductError):
            self.product.release(self.owner,dep['id'],pub['id'],model_connection_id=model)
        self.assertEqual(self.product.get_deployment(self.owner,dep['id'])['generation'],1)

    def test_preflight_and_actual_switch_both_reject_quota(self):
        _first,pub,dep=self._service()
        with self.db._tx() as con:
            con.run("INSERT INTO owner_quotas(owner_id,key,limit_value) VALUES(:o,'versions_per_agent',0)",o=self.owner)
        try:
            self.assertFalse(self.governance.preflight(self.owner,dep['id'],pub['id'])['allowed'])
            with self.assertRaises(ProductError):self.product.release(self.owner,dep['id'],pub['id'])
        finally:
            with self.db._tx() as con:con.run('DELETE FROM owner_quotas WHERE owner_id=:o',o=self.owner)

    def test_mem0_nested_model_dependency_is_revalidated(self):
        _first,pub,dep=self._service()
        model=self._model('memory-model')
        memory=self.product.create_memory_instance(self.owner,'memory','mem0',model)
        with self.db._tx() as con:
            con.run("UPDATE model_connections SET state='DISABLED' WHERE id=:i",i=model)
        self.assertFalse(self.governance.preflight(self.owner,dep['id'],pub['id'],memory_instance_id=memory['id'])['allowed'])
        with self.assertRaises(ProductError):
            self.product.release(self.owner,dep['id'],pub['id'],memory_instance_id=memory['id'])
        self.assertEqual(self.product.get_deployment(self.owner,dep['id'])['generation'],1)

    def test_evidence_is_owner_scoped_and_contains_revision_and_failure(self):
        _first,_pub,dep=self._service()
        session=self.product.create_session(self.owner,dep['id'])
        turn=self.product.create_turn(self.owner,session['id'],'hello')
        self.product.finish_turn(turn['id'],'FAILED',error='model provider timeout')
        evidence=self.governance.evidence(self.owner,turn['id'])
        self.assertEqual(evidence['session_id'],session['id'])
        self.assertEqual(evidence['service_revision_id'],dep['revision_id'])
        self.assertEqual(evidence['failure']['source'],'MODEL')
        self.assertEqual(evidence['failure']['termination'],'TIMEOUT')
        with self.assertRaises(ProductError):self.governance.evidence(self.other,turn['id'])
