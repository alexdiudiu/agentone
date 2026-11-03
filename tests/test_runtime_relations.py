import json,sqlite3,time,unittest
from provider.runtime_relations import RuntimeRelations
from provider.agent_domain import Missing
from provider.db import Conflict
from provider.products import Denied
from provider.deployments import Deployments
from tests import test_conversations_core as fixtures


class RuntimeRelationsTests(unittest.TestCase):
    setUp=fixtures.ConversationsCore.setUp
    tearDown=fixtures.ConversationsCore.tearDown
    submit=fixtures.ConversationsCore.submit
    collect=fixtures.ConversationsCore.collect
    success=fixtures.ConversationsCore.success
    def query(self,turn):return RuntimeRelations(self.store).turn('alice',self.conv['id'],turn['id'])
    def admitted(self):
        turn=self.submit();e,parent=self.store.admit();self.assertEqual(e['id'],turn['execution_id']);return turn,e,parent
    def child(self,execution,parent,state='UNKNOWN'):
        with self.store.tx() as con:
            con.execute("INSERT INTO infra_providers VALUES('p','PRIVATE_CONFIG','local-sandbox-v1','/private/PRIVATE_CONFIG','[\"container\"]','ACTIVE','HEALTHY','alice',?)",(time.time(),))
            con.execute("INSERT INTO infra_template_versions VALUES('t','p','PRIVATE_CONFIG','1','container','browser','sha256:fake','fake','none',1,256,'READY','alice',?)",(time.time(),))
            con.execute('INSERT INTO execution_resource_budgets VALUES(?,?,4,2048,2)',(execution['id'],parent['id']))
            con.execute("INSERT INTO capability_resource_leases VALUES('child',?,'key','hash','p','t','container','browser','PRIVATE_CONFIG','PRIVATE_CONFIG',1,256,?, ?,?,?)",(execution['id'],time.time()+300,state,time.time(),time.time()))
    def test_queued_and_canceled_without_allocation_are_not_claimed_released(self):
        turn=self.submit();v=self.query(turn);self.assertEqual(v['cleanup']['state'],'WAITING');self.assertEqual(v['main'],[])
        self.store.cancel(turn['execution_id']);self.assertEqual(self.query(turn)['cleanup']['state'],'NOT_ALLOCATED')
    def test_success_uses_original_publication_and_released_parent(self):
        turn=self.submit();self.success(turn)
        v=self.query(turn);self.assertEqual(v['cleanup']['state'],'RELEASED');self.assertEqual(v['publication_id'],self.pub['id']);self.assertEqual(v['main'][0]['runtime_kind'],'vm')
        self.assertIsNone(v['main'][0]['template_id']);self.assertEqual(v['execution']['state'],'SUCCEEDED')
    def test_child_cleanup_unknown_is_attention_even_when_main_released(self):
        turn,e,parent=self.admitted();self.child(e,parent)
        self.store.set_lease(parent['id'],'RELEASED')
        v=self.query(turn);self.assertEqual(v['children'][0]['parent_lease_id'],parent['id']);self.assertEqual(v['cleanup']['state'],'ATTENTION');self.assertEqual(v['cleanup']['unreleased'],{'main':0,'children':1})
        with self.store.tx() as con:con.execute("UPDATE capability_resource_leases SET state='RELEASED'")
        self.assertEqual(self.query(turn)['cleanup']['state'],'RELEASED')
    def test_call_summaries_never_return_private_json_errors_or_host_metadata(self):
        turn,e,parent=self.admitted();self.child(e,parent,'READY');eid=e['id']
        with self.store.tx() as con:
            con.execute("UPDATE infra_executions SET error='PRIVATE_CONFIG' WHERE id=?",(eid,))
            con.execute("UPDATE runtime_leases SET cleanup_error='PRIVATE_CONFIG',backend_instance_id='PRIVATE_CONFIG' WHERE id=?",(parent['id'],))
            con.execute("INSERT INTO capability_calls VALUES(?,1,'hash',?,'get','OK','{\"secret\":\"PRIVATE_CONFIG\"}',?)",(eid,self.conv['memory_id'],time.time()))
            con.execute("INSERT INTO external_calls VALUES(?,2,'model','hash','OK','{\"secret\":\"PRIVATE_CONFIG\"}',12,?)",(eid,time.time()))
            con.execute("INSERT INTO managed_resource_calls VALUES(?,3,'hash','browser','child','READY',?)",(eid,time.time()))
            con.execute("INSERT INTO managed_tool_calls VALUES(?,4,'PRIVATE_CONFIG','hash','child','OK','{\"secret\":\"PRIVATE_CONFIG\"}',?)",(eid,time.time()))
        v=self.query(turn);self.assertNotIn('PRIVATE_CONFIG',json.dumps(v));self.assertTrue(v['execution']['has_error']);self.assertEqual(v['cleanup']['state'],'ATTENTION');self.assertEqual(v['call_count'],4)
        self.assertEqual(v['calls'][-1]['operation'],'OTHER');self.assertEqual(v['calls'][1]['duration_ms'],12)
    def test_failure_codes_and_exit_status_are_safe_and_distinguishable(self):
        turn,e,parent=self.admitted()
        with self.store.tx() as con:
            con.execute("UPDATE infra_executions SET state='FAILED',error='JOB_EXIT_NONZERO' WHERE id=?",(e['id'],))
            con.execute("UPDATE runtime_jobs SET state='FAILED',exit_code=7,log='PRIVATE_LOG' WHERE execution_id=?",(e['id'],))
        v=self.query(turn);self.assertEqual(v['execution']['error_code'],'JOB_EXIT_NONZERO');self.assertEqual(v['execution']['job']['exit_code'],7);self.assertNotIn('PRIVATE_LOG',json.dumps(v))
        with self.store.tx() as con:con.execute("UPDATE infra_executions SET error='WORKER_RESTARTED' WHERE id=?",(e['id'],))
        self.assertEqual(self.query(turn)['execution']['error_code'],'WORKER_RESTARTED')
        with self.store.tx() as con:con.execute("UPDATE infra_executions SET error='PROVIDER_ERROR:PRIVATE_LOG' WHERE id=?",(e['id'],))
        self.assertEqual(self.query(turn)['execution']['error_code'],'PROVIDER_ERROR');self.assertNotIn('PRIVATE_LOG',json.dumps(self.query(turn)))
    def test_wrong_owner_admin_or_other_conversation_cannot_read_turn(self):
        turn=self.submit();projection=RuntimeRelations(self.store)
        with self.store.tx() as con:con.execute("INSERT INTO owner_grants VALUES('bob','platform:manage')")
        with self.assertRaises(Missing):projection.turn('bob',self.conv['id'],turn['id'])
        other=self.domain.create('alice',self.pub['id'],'other')
        with self.assertRaises(Missing):projection.turn('alice',other['id'],turn['id'])
    def test_revoke_blocks_read(self):
        turn=self.submit()
        with self.store.tx() as con:con.execute("DELETE FROM owner_grants WHERE owner='alice' AND permission='invoke'")
        with self.assertRaises(Denied):self.query(turn)
    def test_projection_never_reconciles_or_writes_database(self):
        turn=self.submit();self.store.cancel(turn['execution_id'])
        with sqlite3.connect(self.store.path) as con:before='\n'.join(con.iterdump())
        v=self.query(turn);self.assertEqual(v['execution']['state'],'CANCELED')
        with sqlite3.connect(self.store.path) as con:after='\n'.join(con.iterdump())
        self.assertEqual(before,after)
        self.assertEqual(self.store.query('SELECT state FROM conversation_turns')[0]['state'],'ACTIVE')
    def test_cleared_conversation_can_show_relations_without_reviving_body(self):
        from provider.lifecycle import Lifecycle
        turn=self.submit(message='PRIVATE_INPUT');self.store.cancel(turn['execution_id']);value=self.domain.get('alice',self.conv['id'])
        lifecycle=Lifecycle(self.store);lifecycle.close('alice',self.conv['id'],value['version'],'close');self.assertEqual(lifecycle.cleanup('alice',self.conv['id'],'cleanup')['state'],'DONE')
        v=self.query(turn);self.assertEqual(v['execution']['state'],'CANCELED');self.assertNotIn('PRIVATE_INPUT',json.dumps(v))
        self.assertEqual(self.store.query('SELECT * FROM conversation_messages'),[])
    def test_calls_are_bounded_and_report_truncation(self):
        turn=self.submit();eid=turn['execution_id']
        with self.store.tx() as con:
            con.executemany("INSERT INTO external_calls VALUES(?,?,'model','hash','OK','{}',0,?)",[(eid,i,time.time()) for i in range(1,103)])
        v=self.query(turn);self.assertEqual(len(v['calls']),100);self.assertEqual(v['call_count'],102);self.assertTrue(v['calls_truncated'])
    def test_new_resource_call_kinds_are_visible_without_business_or_document_values(self):
        turn=self.submit();eid=turn['execution_id']
        with self.store.tx() as con:
            for seq,kind in enumerate(('knowledge','mcp_business'),1):
                con.execute("INSERT INTO external_calls VALUES(?,?,?,'hash','OK',?,0,?)",(eid,seq,kind,'{"private":"PRIVATE_BUSINESS_DOCUMENT"}',time.time()))
        v=self.query(turn);self.assertEqual([x['kind'] for x in v['calls']],['knowledge','mcp_business'])
        self.assertNotIn('PRIVATE_BUSINESS_DOCUMENT',json.dumps(v))
    def test_truncated_resources_still_count_a_hidden_cleanup_failure(self):
        turn,e,parent=self.admitted()
        with self.store.tx() as con:
            for n in range(100):
                con.execute("INSERT INTO runtime_leases VALUES(?,?, 'vm',?,NULL,?, ?,1,768,NULL,?)",('zz-'+str(n).zfill(3),e['id'],'instance-'+str(n),'CLEANUP_FAILED' if n==99 else 'RELEASED',time.time()+300,'PRIVATE_TAIL' if n==99 else None))
        v=self.query(turn);self.assertEqual(len(v['main']),100);self.assertTrue(v['resources_truncated']);self.assertEqual(v['cleanup']['recorded_resources']['main'],101)
        self.assertEqual(v['cleanup']['state'],'ATTENTION');self.assertNotIn('PRIVATE_TAIL',json.dumps(v))
    def test_historical_resources_remain_readable_after_template_retirement(self):
        turn,e,parent=self.admitted();self.child(e,parent,'RELEASED')
        with self.store.tx() as con:
            con.execute("UPDATE infra_providers SET state='DISABLED'")
            con.execute("UPDATE infra_template_versions SET state='RETIRED'")
        v=self.query(turn);self.assertEqual(v['children'][0]['template_id'],'t');self.assertEqual(v['children'][0]['provider_id'],'p')
    def test_request_context_mismatch_does_not_serve_a_false_relation(self):
        turn=self.submit()
        with self.store.tx() as con:con.execute('UPDATE infra_executions SET request_json=? WHERE id=?',(json.dumps({'_conversation':{'conversation_id':'other','turn_id':turn['id']}}),turn['execution_id']))
        with self.assertRaises(Conflict):self.query(turn)
    def test_old_endpoint_origin_stays_old_after_switch(self):
        d=Deployments(self.store);service=d.create('alice','Service',self.pub['id'],'service');conv=d.create_conversation('alice',service['id'],'session')
        turn=d.submit('alice',service['id'],conv['conversation_id'],{'expected_version':0,'expected_workspace_revision':0,'input':{'text':'original'}},'turn')
        pub=self.domain.publish('alice',self.product['id'],self.policy,'new','new');d.switch('alice',service['id'],0,pub['id'],'switch')
        v=RuntimeRelations(self.store).turn('alice',conv['conversation_id'],turn['id']);self.assertEqual(v['deployment_origin'],{'deployment_id':service['id'],'generation':1});self.assertEqual(v['publication_id'],self.pub['id'])
    def test_page_cursor_preserves_integer_precision_for_javascript_clients(self):
        from provider.lifecycle import Lifecycle
        d=Deployments(self.store);service=d.create('alice','Service',self.pub['id'],'service');base=2**53+100
        for n in range(21):
            c=d.create_conversation('alice',service['id'],str(n))
            Lifecycle(self.store).close('alice',c['conversation_id'],0,'close-'+str(n));Lifecycle(self.store).cleanup('alice',c['conversation_id'],'cleanup-'+str(n))
            with self.store.tx() as con:con.execute('UPDATE deployment_conversations SET rowid=? WHERE conversation_id=?',(base+n,c['conversation_id']))
        page=RuntimeRelations(self.store).deployment_conversations('alice',service['id'])
        self.assertIsInstance(page['next_cursor'],str);self.assertEqual(page['next_cursor'],str(base+1))
        next_page=RuntimeRelations(self.store).deployment_conversations('alice',service['id'],before=int(page['next_cursor']))
        self.assertEqual(len(next_page['items']),1);self.assertFalse(next_page['has_more'])
    def test_paged_service_history_has_no_duplicate_and_requires_owner(self):
        from provider.lifecycle import Lifecycle
        d=Deployments(self.store);s=d.create('alice','Service',self.pub['id'],'service');ids=[]
        for n in range(23):
            c=d.create_conversation('alice',s['id'],str(n));ids.append(c['conversation_id']);Lifecycle(self.store).close('alice',c['conversation_id'],0,'close-'+str(n));self.assertEqual(Lifecycle(self.store).cleanup('alice',c['conversation_id'],'cleanup-'+str(n))['state'],'DONE')
        projection=RuntimeRelations(self.store);first=projection.deployment_conversations('alice',s['id']);second=projection.deployment_conversations('alice',s['id'],before=int(first['next_cursor']))
        self.assertTrue(first['has_more']);self.assertEqual(len(first['items']),20);self.assertEqual(len(second['items']),3);self.assertFalse(second['has_more'])
        self.assertEqual([x['conversation_id'] for x in first['items']+second['items']],list(reversed(ids)))
        with self.assertRaises(Missing):projection.deployment_conversations('bob',s['id'])
        with self.assertRaises(ValueError):projection.deployment_conversations('alice',s['id'],before=True)
