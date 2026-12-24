"""v60b template migration, immutable snapshots, drain and capacity contracts."""
import unittest
from unittest import mock
from agentone import config,sandbox_templates
from agentone.capabilities import CapabilityError
from agentone.lifecycle import LifecycleError
from tests import test_component_lifecycle_pg as components_module

@unittest.skipUnless(__import__('os').environ.get('LEDGER_DSN'),'isolated PostgreSQL DSN required')
class TemplateTests(unittest.TestCase):
 setUpClass=classmethod(components_module.ComponentTests.setUpClass.__func__)
 setUp=components_module.ComponentTests.setUp
 def test_builtin_migration_and_offline_drain(self):
  store=sandbox_templates.TemplateStore(self.db)
  with mock.patch.object(config,'SANDBOX_TEMPLATES',True):
   v=self.caps.get_tool_version(self.owner,'builtin-code-v1')
   self.assertEqual(v['sandbox_template_version_id'],'builtin-code-sandbox-v1')
   old=self.caps.get_or_create_tool_session(self.owner,'old-'+self.owner,'builtin-code-v1')
   self.assertEqual(old['sandbox_template_version_id'],v['sandbox_template_version_id'])
   try:
    store.transition('builtin-code-sandbox','offline',dict(id=self.owner,username='tester'))
    self.assertEqual(self.caps.get_or_create_tool_session(self.owner,'old-'+self.owner,'builtin-code-v1')['id'],old['id'])
    with self.assertRaises(CapabilityError):self.caps.get_or_create_tool_session(self.owner,'new-'+self.owner,'builtin-code-v1')
    with self.assertRaises(LifecycleError):store.transition('builtin-code-sandbox','delete',dict(id=self.owner,username='tester'))
   finally:store.transition('builtin-code-sandbox','restore',dict(id=self.owner,username='tester'))
 def test_capacity_is_revisioned_and_not_applied(self):
  store=sandbox_templates.TemplateStore(self.db);t=store.list()[0];actor=dict(id=self.owner,username='tester')
  p=dict(min_idle=1,max_instances=2,prewarm_enabled=True)
  r=store.capacity(t['id'],p,t['capacity_revision'],actor)
  self.assertFalse(r['capacity_applied'])
  with self.assertRaises(LifecycleError):store.capacity(t['id'],p,t['capacity_revision'],actor)
  with self.assertRaises(LifecycleError):store.capacity(t['id'],dict(min_idle=3,max_instances=1,prewarm_enabled=True),r['capacity_revision'],actor)
 def test_versions_do_not_retarget_old_tools_and_custom_stays_definition(self):
  store=sandbox_templates.TemplateStore(self.db);actor=dict(id=self.owner,username='tester')
  d=dict(runtime_kind='container',tool_kind='code',image=config.CODE_TOOL_IMAGE,resource_profile=dict(memory_limit='512Mi',memory_request='64Mi',cpu_limit='1',cpu_request='100m'),network_policy={},idle_ttl_seconds=12)
  v=store.create_version('builtin-code-sandbox',d,actor)
  self.assertNotEqual(v['id'],'builtin-code-sandbox-v1')
  self.assertEqual(self.caps.get_tool_version(self.owner,'builtin-code-v1')['sandbox_template_version_id'],'builtin-code-sandbox-v1')
  tool=self.caps.create_tool(self.owner,'custom-'+self.owner[:8])
  tv=self.caps.create_tool_version(self.owner,tool['id'],tool_kind='custom',sandbox_template_version_id=v['id'])
  caps=self.caps.normalize(self.owner,{'tool_version_ids':[tv['id']]})
  self.assertFalse(caps['tools']['code']);self.assertFalse(caps['tools']['browser'])
  with self.assertRaises(CapabilityError):self.caps.create_tool_version(self.owner,tool['id'],execution_mode='remote',sandbox_template_version_id=v['id'])
  d['image']='unapproved.invalid/tool:latest'
  with self.assertRaises(LifecycleError):store.create_version('builtin-code-sandbox',d,actor)
 def test_browser_seed_uses_resident_image_and_reads_are_tenant_scoped(self):
  with self.db._tx() as c:
   v=sandbox_templates.version(c,'builtin-browser-sandbox-v1')
  self.assertEqual(v['image'],config.BROWSER_RUNTIME_IMAGE)

 def test_template_rows_obey_tenant_rls(self):
  with self.db._tx() as c:
   c.run("SELECT set_config('app.tenant_id','another-tenant',true)")
   c.run("""INSERT INTO sandbox_templates(id,tenant_id,name)
            VALUES('isolated-template','another-tenant','tenant fixture')
            ON CONFLICT (id) DO NOTHING""")
   c.run("SELECT set_config('app.tenant_id','foreign-tenant',true)")
   self.assertEqual(c.run("SELECT id FROM sandbox_templates WHERE id='isolated-template'"),[])
   self.assertEqual(sandbox_templates.version(c,'builtin-code-sandbox-v1',
                                              for_new=True)['tool_kind'],'code')
   self.assertEqual(c.run("""UPDATE sandbox_templates SET state='OFFLINE'
                             WHERE id='builtin-code-sandbox' RETURNING id"""),[])
