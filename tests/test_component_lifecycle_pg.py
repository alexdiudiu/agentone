"""v60a component safety; must use an isolated *_test database."""
import os,unittest,uuid
from agentone.component_lifecycle import ComponentStore
from agentone.lifecycle import LifecycleError
from agentone.product import ProductStore,ProductError
from agentone.store import PlatformStore
from agentone.capabilities import CapabilityStore,CapabilityError

@unittest.skipUnless(os.environ.get('LEDGER_DSN'),'isolated PostgreSQL DSN required')
class ComponentTests(unittest.TestCase):
 @classmethod
 def setUpClass(cls):
  from provider.task_ledger import Ledger,ensure_test_database
  cls.db=Ledger(os.environ['LEDGER_DSN']);ensure_test_database(cls.db.current_database());cls.db.init_schema(reset=True)
  cls.store=PlatformStore(cls.db);cls.store.init();cls.product=ProductStore(cls.db);cls.product.init();cls.caps=CapabilityStore(cls.db);cls.caps.init();cls.components=ComponentStore(cls.db)
 def setUp(self):
  self.owner=self.store.create_user('component-'+uuid.uuid4().hex,'placeholder-'+uuid.uuid4().hex)
 def test_memory_isolation_state_and_audit(self):
  m=self.product.create_memory_instance(self.owner,'memory','explicit')
  with self.assertRaises(LifecycleError):self.components.impact('other','memory-instances',m['id'])
  self.components.transition(self.owner,'memory-instances',m['id'],'offline','tester','ACTIVE')
  with self.db._tx() as c:
   with self.assertRaises(ProductError):self.product._require_memory_instance(c,self.owner,m['id'])
  with self.assertRaises(LifecycleError):self.components.transition(self.owner,'memory-instances',m['id'],'delete','tester','ACTIVE')
  self.components.transition(self.owner,'memory-instances',m['id'],'restore','tester','OFFLINE')
  self.components.transition(self.owner,'memory-instances',m['id'],'offline','tester','ACTIVE')
  self.components.transition(self.owner,'memory-instances',m['id'],'delete','tester','OFFLINE')
  self.assertEqual(self.product.list_memory_instances(self.owner),[])
  self.assertNotEqual(self.product.create_memory_instance(self.owner,'memory','explicit')['id'],m['id'])
  with self.db._tx() as c:self.assertEqual(c.run("SELECT count(*) FROM audit_events WHERE owner_id=:o",o=self.owner)[0][0],4)
 def test_memory_data_protects_deletion_and_is_not_erased(self):
  m=self.product.create_memory_instance(self.owner,'memory','explicit');ctx=dict(owner_id=self.owner,agent_id='agent',memory_instance_id=m['id'])
  self.caps.memory_put(ctx,'long_term','preference','Chinese')
  report=self.components.impact(self.owner,'memory-instances',m['id']);self.assertFalse(report['can_delete'])
  self.components.transition(self.owner,'memory-instances',m['id'],'offline','tester')
  with self.assertRaises(LifecycleError):self.components.transition(self.owner,'memory-instances',m['id'],'delete','tester')
  self.assertEqual(self.caps.memory_get(ctx,'long_term','preference')['value'],'Chinese')
 def test_tool_drains_existing_session_but_blocks_new_binding(self):
  tool=self.caps.create_tool(self.owner,'tool-'+uuid.uuid4().hex[:8]);v=self.caps.create_tool_version(self.owner,tool['id'])
  old=self.caps.get_or_create_tool_session(self.owner,'session-old',v['id'])
  self.components.transition(self.owner,'tools',tool['id'],'offline','tester')
  self.assertEqual(self.caps.get_or_create_tool_session(self.owner,'session-old',v['id'])['id'],old['id'])
  with self.assertRaises(CapabilityError):self.caps.get_or_create_tool_session(self.owner,'session-new',v['id'])
  with self.assertRaises(CapabilityError):self.caps.normalize(self.owner,{'tool_version_ids':[v['id']]})
  with self.assertRaises(LifecycleError):self.components.transition(self.owner,'tools',tool['id'],'delete','tester')
  with self.assertRaises(LifecycleError):self.components.transition(self.owner,'tools','builtin-code','offline','tester')
 def test_history_model_reference_is_retained_without_retaining_credentials(self):
  mid=str(uuid.uuid4());aid=str(uuid.uuid4())
  with self.db._tx() as c:
   c.run("INSERT INTO model_connections(id,owner_id,name,base_url,model,secret_ref,secret_ciphertext) VALUES(:i,:o,'model','https://example.invalid','test','fernet','private-placeholder')",i=mid,o=self.owner)
   c.run("INSERT INTO platform_agents(id,user_id,name,runtime_kind) VALUES(:i,:o,'agent','container')",i=aid,o=self.owner)
   c.run("INSERT INTO agent_versions(id,agent_id,owner_id,seq,mode,runtime_kind,model_connection_id) VALUES(:i,:a,:o,1,'configured','container',:m)",i=str(uuid.uuid4()),a=aid,o=self.owner,m=mid)
  report=self.components.impact(self.owner,'models',mid);self.assertTrue(report['can_delete']);self.assertNotIn('private-placeholder',str(report))
  self.components.transition(self.owner,'models',mid,'offline','tester')
  self.components.transition(self.owner,'models',mid,'delete','tester')
  with self.db._tx() as c:
   self.assertIsNone(c.run('SELECT secret_ciphertext FROM model_connections WHERE id=:i',i=mid)[0][0])
   self.assertEqual(c.run('SELECT count(*) FROM agent_versions WHERE model_connection_id=:i',i=mid)[0][0],1)

 def test_unreferenced_tool_delete_releases_name_without_deleting_versions(self):
  tool=self.caps.create_tool(self.owner,'reusable')
  v=self.caps.create_tool_version(self.owner,tool['id'])
  self.components.transition(self.owner,'tools',tool['id'],'offline','tester')
  self.components.transition(self.owner,'tools',tool['id'],'delete','tester')
  self.assertNotEqual(self.caps.create_tool(self.owner,'reusable')['id'],tool['id'])
  with self.db._tx() as c:self.assertEqual(c.run('SELECT count(*) FROM tool_versions WHERE id=:i',i=v['id'])[0][0],1)
