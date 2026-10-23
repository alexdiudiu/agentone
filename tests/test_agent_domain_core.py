import base64
import hashlib
import json
import tempfile
import unittest
from unittest.mock import patch

from provider.agent_domain import AgentDomain, Missing, Quota, PROTOCOL, files_checked
from provider.db import Conflict, Store
from provider.worker import Worker


def encoded(data):
    return base64.b64encode(data).decode()


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(self.tmp.name); self.store.init()
        self.store.seed_users({'a':{'token':'a'*40,'role':'user'},'b':{'token':'b'*40,'role':'user'}})
        self.domain = AgentDomain(self.store)
        self.asset = self.domain.asset('a','test')
        self.source = b'import json; print(json.dumps({"protocol":"agentone-python-v1","result":{}}))'
        self.version = self.domain.version('a',self.asset['id'],encoded(self.source),hashlib.sha256(self.source).hexdigest(),PROTOCOL)
        self.workspace = self.domain.workspace('a','workspace')
        self.revision = self.domain.revision('a',self.version['id'],self.workspace['id'],{'runtime_kind':'auto','required_isolation':'dedicated_kernel','timeout_seconds':30})

    def tearDown(self):
        self.tmp.cleanup()

    def submit(self,key='run'):
        return self.domain.submit('a',self.revision['id'],0,{'question':'hello'},key)

    def collecting(self):
        eid = self.submit(); row, lease = self.store.admit()
        self.store.transition(eid,'RUNNING');self.store.job(eid,'RUNNING')
        self.store.transition(eid,'COLLECTING')
        return eid,row,lease

    def test_ownership_and_immutable_version_revision(self):
        with self.assertRaises(Missing): self.domain.get_workspace('b',self.workspace['id'])
        with self.assertRaises(Missing): self.domain.revision('b',self.version['id'],self.workspace['id'],{'runtime_kind':'auto','required_isolation':'dedicated_kernel','timeout_seconds':30})
        with self.assertRaises(Missing): self.domain.submit('b',self.revision['id'],0,{},'foreign')
        other=self.domain.version('a',self.asset['id'],encoded(b'print(3)'),hashlib.sha256(b'print(3)').hexdigest(),PROTOCOL)
        eid=self.submit()
        refs=json.loads(self.store.query('SELECT request_json FROM infra_executions')[0]['request_json'])['_agent']
        self.assertEqual(refs['version_id'],self.version['id'])
        self.assertNotEqual(refs['version_id'],other['id'])
        with self.assertRaises(ValueError): self.domain.version('a',self.asset['id'],encoded(b'print(3)'),'0'*64,PROTOCOL)

    def test_workspace_files_revision_quota_and_delete(self):
        value=self.domain.update_workspace('a',self.workspace['id'],0,{'state.json':encoded(b'{"n":1}')})
        self.assertEqual(value['revision'],1)
        with self.assertRaises(Conflict): self.domain.update_workspace('a',self.workspace['id'],0,{})
        for name in ('../escape','a/b','/etc/passwd','..','a\\b'):
            with self.assertRaises(ValueError): files_checked({name:encoded(b'x')})
        with self.assertRaises(Quota): files_checked({'large':encoded(b'x'*32001)})
        with self.assertRaises(Quota): files_checked({str(i):encoded(b'x'*32000) for i in range(5)})
        self.domain.delete_workspace('a',self.workspace['id'])
        with self.assertRaises(Missing): self.domain.get_workspace('a',self.workspace['id'])
        self.assertEqual(self.store.query('SELECT sum(size) n FROM workspace_snapshots')[0]['n'],0)
        self.assertTrue(all(x['files_json']=='{}' for x in self.store.query('SELECT files_json FROM workspace_snapshots')))
        with self.assertRaises(Missing): self.submit()

    def test_busy_from_queued_through_cleanup_and_idempotency(self):
        eid=self.submit()
        self.assertEqual(self.submit(),eid)
        with self.assertRaises(Conflict): self.domain.submit('a',self.revision['id'],0,{'changed':1},'run')
        with self.assertRaises(Conflict): self.submit('second')
        with self.assertRaises(Conflict): self.domain.update_workspace('a',self.workspace['id'],0,{})
        with self.assertRaises(Conflict): self.domain.delete_workspace('a',self.workspace['id'])
        _,lease=self.store.admit();self.store.transition(eid,'FAILED','TEST')
        self.store.set_lease(lease['id'],'CLEANUP_FAILED')
        with self.assertRaises(Conflict): self.domain.delete_workspace('a',self.workspace['id'])
        self.store.set_lease(lease['id'],'RELEASED')
        self.domain.delete_workspace('a',self.workspace['id'])
        # Old successful/failed request remains idempotent after deletion.
        self.assertEqual(self.submit(),eid)

    def test_atomic_commit_wins_before_cancel_and_recovery_preserves_it(self):
        eid,row,lease=self.collecting()
        self.assertTrue(self.domain.complete(row,{'count':1},{'state.json':encoded(b'{"n":1}')},True,'ok'))
        self.store.cancel(eid)
        self.assertEqual(self.store.query('SELECT state FROM infra_executions')[0]['state'],'SUCCEEDED')
        self.assertEqual(self.store.query('SELECT state FROM runtime_jobs')[0]['state'],'SUCCEEDED')
        self.assertEqual(self.domain.get_workspace('a',self.workspace['id'])['revision'],1)
        self.assertEqual(len(self.store.query('SELECT * FROM artifacts')),2)
        class Backend:
            def destroy(self,_): pass
        Worker(self.store,{'microvm':Backend()}).recover()
        self.assertEqual(self.domain.get_workspace('a',self.workspace['id'])['revision'],1)
        self.assertEqual(self.store.query('SELECT state FROM runtime_jobs')[0]['state'],'SUCCEEDED')

    def test_cancel_first_never_commits(self):
        eid,row,lease=self.collecting();self.store.cancel(eid)
        self.assertFalse(self.domain.complete(row,{}, {'state':encoded(b'bad')}, True,''))
        self.assertEqual(self.domain.get_workspace('a',self.workspace['id'])['revision'],0)
        self.assertEqual(self.store.query('SELECT * FROM artifacts'),[])

    def test_database_error_rolls_back_snapshot_and_success(self):
        eid,row,lease=self.collecting()
        original=self.store.event
        def fail(con,ref,kind,detail=''):
            if kind=='SUCCEEDED': raise RuntimeError('controlled transaction failure')
            original(con,ref,kind,detail)
        with patch.object(self.store,'event',side_effect=fail):
            with self.assertRaises(RuntimeError): self.domain.complete(row,{}, {'state':encoded(b'bad')}, True,'')
        self.assertEqual(self.domain.get_workspace('a',self.workspace['id'])['revision'],0)
        self.assertEqual(self.store.query('SELECT * FROM artifacts'),[])
        self.assertEqual(self.store.query('SELECT state FROM infra_executions')[0]['state'],'COLLECTING')

    def test_no_commit_and_explicit_empty_commit_differ(self):
        eid,row,lease=self.collecting()
        self.domain.complete(row,{}, {}, False,'')
        self.assertEqual(self.domain.get_workspace('a',self.workspace['id'])['revision'],0)
        self.store.set_lease(lease['id'],'RELEASED')
        eid=self.domain.submit('a',self.revision['id'],0,{},'empty');row,lease=self.store.admit()
        self.store.transition(eid,'COLLECTING')
        self.domain.complete(row,{}, {}, True,'')
        self.assertEqual(self.domain.get_workspace('a',self.workspace['id'])['revision'],1)

    def test_source_integrity_and_independent_kernel(self):
        from provider.planner import PlanningError,plan
        with self.assertRaises(PlanningError): self.domain.revision('a',self.version['id'],self.workspace['id'],{'runtime_kind':'container','required_isolation':'dedicated_kernel','timeout_seconds':30})
        with self.assertRaises(PlanningError): plan({'task_kind':'byo_agent','runtime_kind':'container','required_isolation':'any','timeout_seconds':30})
        eid=self.submit(); row,lease=self.store.admit()
        code,context,files=self.domain.prepare(row)
        self.assertEqual(code,self.source);self.assertEqual(context['workspace']['revision'],0)
        self.assertNotIn('token',json.dumps(context))
        with self.store.tx() as con: con.execute("UPDATE agent_versions SET source_b64=? WHERE id=?",(encoded(b'changed'),self.version['id']))
        with self.assertRaises(ValueError): self.domain.prepare(row)

    def test_history_and_resource_quotas(self):
        files={str(i):encoded(b'x'*32000) for i in range(4)}
        rev=0
        for _ in range(8):
            rev=self.domain.update_workspace('a',self.workspace['id'],rev,files)['revision']
        with self.assertRaises(Quota): self.domain.update_workspace('a',self.workspace['id'],rev,files)
        for _ in range(7): self.domain.workspace('a','extra')
        with self.assertRaises(Quota): self.domain.workspace('a','excess')
