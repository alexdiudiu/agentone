import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch
from provider.db import Store,Conflict
from provider.harness_contract import CAPABILITIES
from provider.managed_contract import IMPLEMENTATIONS
from provider import infra_configuration
from provider.runtime_configuration import configure
from provider.memory_forget import ForgetLedger


class RuntimeConfiguration(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.store=Store(self.root/'data');self.store.init();self.config=self.root/'runtime.json'
        for p in [patch.dict(CAPABILITIES),patch.dict(IMPLEMENTATIONS),patch.object(infra_configuration,'EXTRA_PROFILES',[])]:p.start();self.addCleanup(p.stop)
        p=patch.dict(os.environ,{'PROVIDER_RUNTIME_CONFIGURATION':str(self.config),'PROVIDER_MEMORY_LEDGER':''});p.start();self.addCleanup(p.stop)
    def write(self,enabled,**extra):self.config.write_text(json.dumps({'version':1,'enabled':enabled}|extra))
    def test_unconfigured_does_not_activate_or_grant(self):
        with patch.dict(os.environ,{'PROVIDER_RUNTIME_CONFIGURATION':''}):self.assertEqual(configure(self.store)['managed_adapters'],{})
        self.assertTrue(all(CAPABILITIES[k]['state']=='planned' for k in ('browser','code_execution','memory_longterm','mcp_remote')))
        self.assertEqual(self.store.query('SELECT * FROM owner_grants'),[])
    def test_memory_requires_independent_available_ledger(self):
        self.write(['memory_longterm'])
        with self.assertRaises(Conflict):configure(self.store)
        ledger=ForgetLedger.initialize(self.root/'journal')
        with patch.dict(os.environ,{'PROVIDER_MEMORY_LEDGER':str(ledger.path)}):configure(self.store)
        self.assertEqual(CAPABILITIES['memory_longterm']['state'],'implemented')

    def test_unavailable_journal_does_not_block_recovery_adapter_boot(self):
        self.write(['memory_longterm'])
        with patch.dict(os.environ,{'PROVIDER_MEMORY_LEDGER':str(self.root/'unavailable-ledger')}):
            result=configure(self.store)
        self.assertEqual(result['managed_adapters'],{})
    def test_pinned_adapters_and_profiles_match_api_and_worker(self):
        self.write(['browser','code_execution']);adapter=Mock();adapter.implementation_sha256='sha256:'+'a'*64
        with patch('provider.browser_published.PublishedBrowser',return_value=adapter),patch('provider.code_adapter.CodeAdapter',return_value=adapter),patch('provider.browser_adapter.security_options',return_value=[]):
            result=configure(self.store)
        self.assertEqual(set(result['capability_adapters']),{('container','browser'),('container','code')})
        self.assertEqual(len(result['managed_adapters']),2)
        self.assertEqual(len(infra_configuration.catalog()['profiles']),5)
        self.assertEqual(CAPABILITIES['browser']['implementation_id'],'browser-managed-https-v1')
        self.assertEqual(self.store.query('SELECT * FROM owner_grants'),[])
    def test_unknown_fields_duplicate_or_remote_without_enable_rejected(self):
        for body in ({'version':1,'enabled':['unknown']},{'version':1,'enabled':['browser','browser']},{'version':1,'enabled':[],'endpoint':'bad'},{'version':1,'enabled':[],'remote':{}}):
            self.config.write_text(json.dumps(body))
            with self.assertRaises(ValueError):configure(self.store)

    def test_remote_outage_does_not_block_worker_boot_or_dial_network(self):
        self.write(['mcp_remote'],remote={'url':'https://fixture.invalid/mcp','token':'fixed-fixture-token','ca_pem':None})
        backend=Mock();backend.python='/opt/mcp-venv/bin/python'
        from provider.mcp_remote_bindings import BACKENDS
        with patch.dict(BACKENDS),patch('provider.mcp_remote_backend.RemoteMCPBackend',return_value=backend),patch('provider.runtime_configuration.subprocess.run',return_value=SimpleNamespace(stdout='2.3.0\n')):
            configure(self.store)
            backend.assert_not_called()
