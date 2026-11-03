import concurrent.futures
import unittest
from provider.lifecycle import Lifecycle
from provider.db import Conflict
from provider.agent_domain import Missing
from tests import test_conversations_core as core


class Availability(unittest.TestCase):
    setUp=core.ConversationsCore.setUp
    tearDown=core.ConversationsCore.tearDown
    submit=core.ConversationsCore.submit
    def action(self,online,revision=0,key='status'):
        return Lifecycle(self.store).availability('alice',self.product['id'],online,revision,key)
    def test_offline_all_publications_and_new_work_then_explicit_restore(self):
        other=self.domain.publish('alice',self.product['id'],self.policy,'second','second')
        first=self.action(False);self.assertEqual(self.action(False),first)
        self.assertTrue(all(p['state']=='OFFLINE' for p in self.domain.publications('alice')))
        for fn in [lambda:self.domain.publish('alice',self.product['id'],self.policy,'','new'),lambda:self.domain.create('alice',other['id'],'new'),lambda:self.submit('new'),lambda:self.domain.set_online('alice',other['id'],1,True)]:
            with self.assertRaises(Conflict):fn()
        self.action(True,1,'restore')
        self.assertTrue(all(p['state']=='OFFLINE' for p in self.domain.publications('alice')))
        self.domain.set_online('alice',self.pub['id'],1,True)
        self.assertIsNotNone(self.submit('after-online'))
    def test_active_execution_continues_and_stale_or_foreign_toggle_rejected(self):
        turn=self.submit();execution,lease=self.store.admit();self.store.set_lease(lease['id'],'READY');self.store.transition(execution['id'],'RUNNING')
        self.action(False)
        self.assertEqual(self.store.query('SELECT cancel_requested FROM infra_executions WHERE id=?',(execution['id'],))[0]['cancel_requested'],0)
        with self.assertRaises(Conflict):self.action(True,0,'stale')
        with self.assertRaises(Missing):Lifecycle(self.store).availability('bob',self.product['id'],True,1,'foreign')
    def test_archived_deleted_agent_cannot_restore(self):
        self.action(False);Lifecycle(self.store).product('alice',self.product['id'],'delete','delete')
        with self.assertRaises(Conflict):self.action(True,1,'restore')
    def test_publish_and_offline_are_serialized(self):
        def publish():
            try:return self.domain.publish('alice',self.product['id'],self.policy,'race','race')['id']
            except Conflict:return None
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            a=pool.submit(publish);b=pool.submit(self.action,False);a.result();b.result()
        self.assertTrue(all(p['state']=='OFFLINE' for p in self.domain.publications('alice')))
    def test_legacy_schema_upgrade_preserves_old_rows(self):
        with self.store.tx() as con:
            con.execute('DROP TABLE agent_availability');con.execute('DELETE FROM schema_version WHERE version=18')
            old=[tuple(r) for r in con.execute('SELECT * FROM conversation_publications')]
        self.store.init();self.store.init()
        with self.store.tx() as con:
            self.assertEqual(old,[tuple(r) for r in con.execute('SELECT * FROM conversation_publications')])
            self.assertEqual(Lifecycle.availability_view(con,'alice',self.product['id']),{'state':'ONLINE','revision':0})
