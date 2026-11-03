import concurrent.futures
import tempfile
import time
import unittest

from provider.agent_domain import Missing, Quota
from provider.db import Conflict, Store
from provider.infra_configuration import configuration_hash
from provider.resource_ledger import ResourceLedger
from tests.test_provider_core import REQUEST


class ResourceLedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(self.tmp.name)
        self.store.init()
        self.store.seed_users({'user-a': {'role': 'user', 'token': 'a'*40}})
        self.execution = self.store.submit('user-a', REQUEST, 'main')
        _, self.parent = self.store.admit()
        self.store.set_lease(self.parent['id'], 'READY')
        self.parent = self.store.query('SELECT * FROM runtime_leases WHERE id=?', (self.parent['id'],))[0]
        self.store.transition(self.execution, 'RUNNING')
        with self.store.tx() as con:
            # Explicit fake infrastructure, never passed to an allocator.
            con.execute("INSERT INTO infra_providers VALUES('p','Fake','local-sandbox-v1','fake','[\"container\"]','ACTIVE','HEALTHY','user-a',?)", (time.time(),))
            con.execute("INSERT INTO infra_registry_control VALUES('p',1,?,?,'{}')", (time.time(), configuration_hash()))
            for ref, purpose in [('browser', 'browser'), ('code', 'code')]:
                con.execute("INSERT INTO infra_template_versions VALUES(?,'p',?,'1','container',?,?,'fake','none',1,256,'READY','user-a',?)",
                            (ref, ref, purpose, 'sha256:' + 'a'*64, time.time()))
        self.ledger = ResourceLedger(self.store)
        self.cpu = self.parent['cpu'] + 1
        self.memory = self.parent['memory_mb'] + 256
        self.configure()

    def tearDown(self):
        self.tmp.cleanup()

    def configure(self):
        self.ledger.configure(self.execution, self.parent['id'], cpu=self.cpu, memory_mb=self.memory, max_children=2)

    def reserve(self, key='one', template='browser'):
        return self.ledger.reserve(self.execution, key, template)

    def test_concurrent_same_key_is_one_intent_and_budget_includes_main(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            rows = list(pool.map(lambda _: self.reserve(), range(12)))
        self.assertEqual(len({r['id'] for r in rows}), 1)
        self.assertEqual(rows[0]['expires_at'], self.parent['expires_at'])
        with self.assertRaises(Quota):
            self.reserve('two', 'code')
        with self.assertRaises(Conflict):
            self.reserve('one', 'code')

    def test_concurrent_different_requests_cannot_overbook(self):
        def create(key):
            try:
                return self.reserve(key)['id']
            except Quota:
                return None
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            rows = list(pool.map(create, [str(x) for x in range(12)]))
        self.assertEqual(sum(r is not None for r in rows), 1)

    def test_budget_is_immutable_and_parent_identity_cannot_be_substituted(self):
        self.configure()
        with self.assertRaises(Conflict):
            self.ledger.configure(self.execution, self.parent['id'], cpu=self.cpu+1, memory_mb=self.memory, max_children=2)
        with self.assertRaises(Missing):
            self.ledger.configure(self.execution, 'foreign', cpu=self.cpu, memory_mb=self.memory, max_children=2)
        with self.assertRaises(ValueError):
            self.ledger.configure(self.execution, self.parent['id'], cpu=True, memory_mb=self.memory, max_children=2)

    def test_create_claim_survives_restart_and_unknown_is_not_recreated(self):
        row = self.reserve()
        self.ledger.claim_create(row['id'])
        restarted = ResourceLedger(Store(self.tmp.name))
        self.assertEqual(restarted.pending()[0]['state'], 'CREATING')
        with self.assertRaises(Conflict):
            restarted.claim_create(row['id'])
        unknown = restarted.observe(row['id'], 'unknown')
        self.assertEqual(unknown['state'], 'UNKNOWN')
        self.assertEqual(unknown['instance_name'], row['instance_name'])
        with self.assertRaises(Quota):
            self.reserve('two')
        with self.assertRaises(Conflict):
            restarted.claim_create(row['id'])
        self.assertEqual(restarted.observe(row['id'], 'exists', 'instance-1')['state'], 'READY')

    def test_cleanup_failure_holds_budget_until_confirmed_absent(self):
        row = self.reserve()
        self.ledger.claim_create(row['id'])
        self.ledger.observe(row['id'], 'exists', 'instance-1')
        self.ledger.begin_release(row['id'])
        self.assertEqual(self.ledger.observe(row['id'], 'unknown')['state'], 'CLEANUP_FAILED')
        with self.assertRaises(Quota):
            self.reserve('two')
        self.ledger.begin_release(row['id'])
        with self.assertRaises(Conflict):
            self.ledger.observe(row['id'], 'absent')
        self.assertEqual(self.ledger.observe(row['id'], 'absent', creation_settled=True)['state'], 'RELEASED')
        self.assertEqual(self.ledger.observe(row['id'], 'absent', creation_settled=True)['state'], 'RELEASED')
        with self.assertRaises(Conflict):
            self.ledger.observe(row['id'], 'exists', 'instance-1')
        self.assertEqual(self.reserve('two')['state'], 'INTENT')
        self.assertEqual(self.reserve()['state'], 'RELEASED')

    def test_cancellation_blocks_new_and_claimed_creation_but_allows_cleanup(self):
        row = self.reserve()
        self.store.cancel(self.execution)
        with self.assertRaises(Conflict):
            self.reserve('two')
        with self.assertRaises(Conflict):
            self.ledger.claim_create(row['id'])
        self.assertEqual(self.ledger.begin_release(row['id'])['state'], 'RELEASED')

    def test_provider_drain_and_template_retirement_block_create_claim(self):
        row = self.reserve()
        for sql in ["UPDATE infra_providers SET state='DRAINING'", "UPDATE infra_providers SET state='ACTIVE';"]:
            with self.store.tx() as con:
                con.execute(sql)
            if 'DRAINING' in sql:
                with self.assertRaises(Conflict):
                    self.ledger.claim_create(row['id'])
        with self.store.tx() as con:
            con.execute("UPDATE infra_template_versions SET state='RETIRED'")
        with self.assertRaises(Conflict):
            self.ledger.claim_create(row['id'])
        self.assertEqual(self.ledger.begin_release(row['id'])['state'], 'RELEASED')

    def test_expired_parent_and_stale_health_fail_closed(self):
        row = self.reserve()
        with self.store.tx() as con:
            con.execute('UPDATE infra_registry_control SET checked_at=0')
        with self.assertRaises(Conflict):
            self.ledger.claim_create(row['id'])
        with self.store.tx() as con:
            con.execute('UPDATE infra_registry_control SET checked_at=?', (time.time(),))
            con.execute('UPDATE runtime_leases SET expires_at=0')
        with self.assertRaises(Conflict):
            self.reserve('two')

    def test_reconciliation_after_parent_end_records_fact_without_reviving_lease(self):
        row = self.reserve()
        self.ledger.claim_create(row['id'])
        self.store.transition(self.execution, 'FAILED')
        self.assertEqual(self.ledger.observe(row['id'], 'exists', 'instance-1')['state'], 'READY')
        with self.assertRaises(Conflict):
            self.ledger.claim_create(row['id'])
        self.ledger.begin_release(row['id'])
        self.assertEqual(self.ledger.observe(row['id'], 'absent', creation_settled=True)['state'], 'RELEASED')

    def test_template_content_drift_is_rejected_before_create(self):
        row = self.reserve()
        with self.store.tx() as con:
            con.execute("UPDATE infra_template_versions SET image_digest=? WHERE id='browser'", ('sha256:'+'b'*64,))
        with self.assertRaises(Conflict):
            self.ledger.claim_create(row['id'])

    def test_child_count_limit_is_separate_from_cpu_and_memory(self):
        self.ledger.begin_release(self.reserve()['id'])
        with self.store.tx() as con:
            con.execute('DELETE FROM capability_resource_leases')
            con.execute('DELETE FROM execution_resource_budgets')
        self.ledger.configure(self.execution, self.parent['id'], cpu=self.cpu+5, memory_mb=self.memory+4096, max_children=1)
        self.reserve()
        with self.assertRaises(Quota):
            self.reserve('two')

    def test_backend_identity_cannot_change_and_release_observation_stays_releasing(self):
        row = self.reserve()
        with self.assertRaises(Conflict):
            self.ledger.observe(row['id'], 'exists', 'instance-1')
        self.ledger.claim_create(row['id'])
        self.ledger.observe(row['id'], 'exists', 'instance-1')
        with self.assertRaises(Conflict):
            self.ledger.observe(row['id'], 'exists', 'instance-2')
        self.ledger.begin_release(row['id'])
        self.assertEqual(self.ledger.observe(row['id'], 'exists', 'instance-1')['state'], 'RELEASING')

    def test_schema13_upgrade_is_additive_repeatable_and_creates_no_resources(self):
        with self.store.tx() as con:
            con.execute('DROP TABLE capability_resource_leases')
            con.execute('DROP TABLE execution_resource_budgets')
            con.execute('DELETE FROM schema_version WHERE version>=14')
            names = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name!='schema_version'")]
            before = {name: [tuple(r) for r in con.execute('SELECT * FROM '+name+' ORDER BY rowid')] for name in names}
        self.store.init()
        self.store.init()
        with self.store.tx() as con:
            after = {name: [tuple(r) for r in con.execute('SELECT * FROM '+name+' ORDER BY rowid')] for name in names}
        self.assertEqual(before, after)
        self.assertEqual(self.ledger.pending(), [])
        self.assertEqual(self.store.query('SELECT * FROM execution_resource_budgets'), [])
