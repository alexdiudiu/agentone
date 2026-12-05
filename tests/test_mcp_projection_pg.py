"""v60c catalog snapshots, isolation, drift and legacy compatibility."""
import json,os,unittest,uuid
from unittest import mock
from agentone import config,mcp_projection
from agentone.capabilities import CapabilityError
from agentone.lifecycle import LifecycleError
from tests import test_component_lifecycle_pg as components_module

@unittest.skipUnless(os.environ.get('LEDGER_DSN'),'isolated PostgreSQL DSN required')
class ProjectionTests(unittest.TestCase):
 setUpClass=classmethod(components_module.ComponentTests.setUpClass.__func__)
 def setUp(self):
  components_module.ComponentTests.setUp(self);self.sid=str(uuid.uuid4());self.catalog=[{'name':'lookup','description':'Lookup','inputSchema':{'type':'object','properties':{}}}]
  with self.db._tx() as c:
   c.run("INSERT INTO mcp_servers(id,owner_id,name,url,tools,catalog_sha256) VALUES(:i,:o,'crm','https://example.invalid/mcp',CAST(:t AS jsonb),'catalog-a')",i=self.sid,o=self.owner,t=json.dumps(self.catalog))
  self.flags=mock.patch.multiple(config,MCP_TOOL_PROJECTION=True,MCP_EXTERNAL_ENABLED=True);self.flags.start();self.addCleanup(self.flags.stop)
 def binding(self):return {'server_id':self.sid,'tools':['lookup']}
 def test_pin_and_readonly_projection_have_no_sandbox(self):
  b=self.caps.normalize(self.owner,{'mcp_external':[self.binding()]})['mcp_external'][0]
  self.assertEqual(b['catalog_sha256'],'catalog-a');self.assertEqual(len(b['tool_version_ids']),1)
  tool=next(x for x in self.caps.list_tools(self.owner) if x.get('source_ref')==self.sid)
  v=self.caps.get_tool_version(self.owner,b['tool_version_ids'][0]);self.assertEqual(v['execution_mode'],'remote');self.assertIsNone(v['sandbox_template_version_id'])
  with self.assertRaises(CapabilityError):self.caps.create_tool_version(self.owner,tool['id'])
  with self.assertRaises(LifecycleError):self.components.transition(self.owner,'tools',tool['id'],'offline','tester')
  with self.assertRaises(CapabilityError):self.caps.get_tool_version('other',v['id'])
  before=self.caps.list_tool_versions(self.owner,tool['id'])
  self.caps.normalize(self.owner,{'mcp_external':[b]})
  self.assertEqual(len(before),len(self.caps.list_tool_versions(self.owner,tool['id'])))
 def test_drift_blocks_context_and_side_effect_even_when_flag_is_off(self):
  caps=self.caps.normalize(self.owner,{'mcp_external':[self.binding()]});b=caps['mcp_external'][0]
  with self.db._tx() as c:c.run("UPDATE mcp_servers SET catalog_sha256='catalog-b' WHERE id=:i",i=self.sid)
  with mock.patch.object(config,'MCP_TOOL_PROJECTION',False),mock.patch('agentone.mcp_external.call_tool') as remote:
   with self.assertRaisesRegex(CapabilityError,'MCP_CATALOG_DRIFT'):self.caps.runtime_context(self.owner,caps)
   with self.assertRaisesRegex(CapabilityError,'MCP_CATALOG_DRIFT'):self.caps.mcp_external_call(self.owner,self.sid,'lookup',{},binding=b)
   remote.assert_not_called()
 def test_legacy_binding_is_readable_but_explicit_pin_is_not_downgraded(self):
  with mock.patch.object(config,'MCP_TOOL_PROJECTION',False):
   legacy=self.caps.normalize(self.owner,{'mcp_external':[self.binding()]})
   self.assertNotIn('catalog_sha256',legacy['mcp_external'][0]);self.assertEqual(len(self.caps.runtime_context(self.owner,legacy)['mcp_external']),1)
  pinned=self.caps.normalize(self.owner,legacy)
  bad={**pinned['mcp_external'][0],'tool_version_ids':[str(uuid.uuid4())]}
  with self.assertRaisesRegex(CapabilityError,'MCP_CATALOG_DRIFT'):self.caps.normalize(self.owner,{'mcp_external':[bad]})
  with mock.patch.object(config,'MCP_TOOL_PROJECTION',False):
   self.assertEqual(self.caps.normalize(self.owner,pinned)['mcp_external'][0]['tool_version_ids'],pinned['mcp_external'][0]['tool_version_ids'])
 def test_refresh_creates_new_versions_and_remote_statistics(self):
  b=self.caps.normalize(self.owner,{'mcp_external':[self.binding()]})['mcp_external'][0]
  tool=next(x for x in self.caps.list_tools(self.owner) if x.get('source_ref')==self.sid)
  with mock.patch('agentone.mcp_external.call_tool',return_value={'content':[{'type':'text','text':'ok'}]}):
   r=self.caps.mcp_external_call(self.owner,self.sid,'lookup',{},binding=b,call_key='test:'+self.owner)
  self.assertEqual(r['tool_version_id'],b['tool_version_ids'][0]);stats=self.caps.tool_usage(self.owner,tool['id']);self.assertEqual(stats['summary']['total_invocations'],1)
  with mock.patch('agentone.mcp_external.fetch_catalog',return_value=self.catalog+[{'name':'new','inputSchema':{'type':'object'}}]):self.caps.refresh_mcp_server(self.owner,self.sid)
  self.assertEqual(len(self.caps.list_tool_versions(self.owner,tool['id'])),2)
  with self.assertRaisesRegex(CapabilityError,'MCP_CATALOG_DRIFT'):self.caps.runtime_context(self.owner,{'mcp_external':[b]})

 def test_release_rejects_pinned_catalog_drift_and_tenant_forgery(self):
  from agentone.product import ProductError
  caps=self.caps.normalize(self.owner,{'mcp_external':[self.binding()]})
  aid=str(uuid.uuid4());vid=str(uuid.uuid4())
  with self.db._tx() as c:
   c.run("INSERT INTO platform_agents(id,user_id,name,runtime_kind) VALUES(:i,:o,'agent','container')",i=aid,o=self.owner)
   c.run("INSERT INTO agent_versions(id,agent_id,owner_id,seq,mode,runtime_kind,capabilities) VALUES(:i,:a,:o,1,'configured','container',CAST(:c AS jsonb))",i=vid,a=aid,o=self.owner,c=json.dumps(caps))
   self.product._validate_release_dependencies(c,self.owner,vid)
   c.run("UPDATE mcp_servers SET catalog_sha256='catalog-changed' WHERE id=:i",i=self.sid)
   with self.assertRaisesRegex(ProductError,'MCP_CATALOG_DRIFT'):self.product._validate_release_dependencies(c,self.owner,vid)
  with self.db._tx() as c:
   c.run("SELECT set_config('app.tenant_id','foreign-tenant',true)")
   with self.assertRaises(LifecycleError):mcp_projection.validate(c,self.owner,{'id':self.sid,'catalog_sha256':'catalog-a'},caps['mcp_external'][0])
