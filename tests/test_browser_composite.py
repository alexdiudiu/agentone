import json
import tempfile
import unittest
from unittest.mock import Mock

import docker
from requests import Response
from requests.exceptions import ReadTimeout

from provider.browser_composite import CompositeBrowser, PROFILE, ONLINE_COMMAND, ONLINE_SERVICE
from provider.resource_ledger import ResourceLedger
from provider.resource_reaper import ResourceReaper
from provider.managed_resources import ManagedResources
from tests import test_resource_ledger as ledger_fixtures
from tests import test_managed_resources as managed_fixtures


class FakeDocker:
    def __init__(self):
        self.items={};self.nets={};self.fail=None;self.created=[]
        self.images=Mock();self.api=Mock()
        self.api.create_endpoint_config.side_effect=lambda **kwargs:kwargs
        self.containers=Mock(get=Mock(side_effect=self.get),create=Mock(side_effect=self.create))
        self.networks=Mock(get=Mock(side_effect=self.net_get),create=Mock(side_effect=self.net_create))
        bridge=Mock(attrs={'Driver':'bridge','Internal':False})
        bridge.connect.side_effect=lambda item,**kwargs:item.attrs['NetworkSettings']['Networks'].update({'bridge':{'IPAddress':'172.17.0.4'}})
        self.nets['bridge']=bridge

    def get(self,name):
        if name not in self.items:raise docker.errors.NotFound('absent')
        return self.items[name]

    def net_get(self,name):
        if name not in self.nets:raise docker.errors.NotFound('absent')
        return self.nets[name]

    def net_create(self,name,**kwargs):
        item=Mock(id='private-network',name=name,attrs={'Driver':kwargs['driver'],'Internal':kwargs['internal'],
            'EnableIPv6':kwargs['enable_ipv6'],'Options':kwargs['options'],'Labels':kwargs['labels'],
            'IPAM':{'Config':[{'Subnet':'172.30.250.0/24'}]},'Containers':{}})
        item.remove.side_effect=lambda:self.nets.pop(name)
        item.name=name
        self.nets[name]=item
        return item

    def create(self,image,**kwargs):
        if self.fail:self.fail(kwargs)
        name=kwargs['name'];self.created.append(kwargs)
        address=kwargs['networking_config'][kwargs['network']]['ipv4_address']
        item=Mock(id=name+'-id',name=name,status='created',labels=kwargs['labels'],
            attrs={'NetworkSettings':{'Networks':{kwargs['network']:{'IPAddress':address}}}})
        net=self.nets[kwargs['network']];net.attrs['Containers'][item.id]={}
        item.start.side_effect=lambda:setattr(item,'status','running')
        item.stop.side_effect=lambda **kw:setattr(item,'status','exited')
        def remove(**kw):self.items.pop(name);net.attrs['Containers'].pop(item.id,None)
        item.remove.side_effect=remove
        def execute(argv):
            if argv[-1]=='shutdown':item.status='exited'
            value={'ready':True}
            if argv[-1]=='inspect':value={'version_page':'--headless=new','sandbox_page':'Layer 1 Sandbox\tNamespace\nPID namespaces\tYes\nSeccomp-BPF sandbox\tYes'}
            return Mock(exit_code=0,output=json.dumps(value).encode())
        item.exec_run.side_effect=execute
        self.items[name]=item
        return item


class CompositeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.client=FakeDocker();self.adapter=CompositeBrowser(self.tmp.name,self.client)
        self.row={'id':'caplease-test','execution_id':'execution-test','instance_name':'aone-cap-test',
                  'runtime_kind':'container','purpose':'browser','template':dict(PROFILE)}

    def test_aggregate_template_matches_actual_two_container_limits(self):
        self.row.update(self.adapter.create(self.row))
        self.assertEqual(sum(x['nano_cpus'] for x in self.client.created),PROFILE['cpu']*10**9)
        self.assertEqual(sum(int(x['mem_limit'][:-1]) for x in self.client.created),PROFILE['memory_mb'])
        for options in self.client.created:
            self.assertTrue(options['read_only']);self.assertEqual(options['cap_drop'],['ALL'])
            self.assertNotIn('volumes',options);self.assertNotIn('ports',options)
        self.assertTrue(self.adapter.load(self.row)['ready'])
        self.assertIsNone(self.adapter.load(self.row)['pending'])

    def test_new_adapter_recovers_all_objects_from_private_journal(self):
        self.row.update(self.adapter.create(self.row))
        second=CompositeBrowser(self.tmp.name,self.client)
        self.assertEqual(second.reconcile_and_destroy(self.row),{'absent':True,'creation_settled':True})
        self.assertFalse(self.client.items);self.assertEqual(set(self.client.nets),{'bridge'})
        self.assertTrue(second.load(self.row)['closed'])
        self.assertTrue(second.reconcile_and_destroy(self.row)['creation_settled'])
        with self.assertRaises(ValueError):second.create(self.row)

    def test_uncertain_create_keeps_pending_and_never_recreates(self):
        self.client.fail=lambda kwargs:(_ for _ in ()).throw(ReadTimeout())
        with self.assertRaises(ReadTimeout):self.adapter.create(self.row)
        self.assertEqual(self.adapter.load(self.row)['pending'],'egress_create')
        self.assertFalse(self.adapter.reconcile_and_destroy(self.row)['creation_settled'])
        with self.assertRaises(ValueError):self.adapter.create(self.row)
        self.assertEqual(self.client.containers.create.call_count,1)

    def test_explicit_rejection_after_partial_creation_can_be_reaped(self):
        response=Response();response.status_code=400
        self.client.fail=lambda kwargs:(_ for _ in ()).throw(docker.errors.APIError('rejected',response=response))
        with self.assertRaises(docker.errors.APIError):self.adapter.create(self.row)
        self.assertIsNone(self.adapter.load(self.row)['pending'])
        self.assertTrue(self.adapter.reconcile_and_destroy(self.row)['creation_settled'])

    def test_proxy_delete_failure_keeps_network_and_can_retry(self):
        self.adapter.create(self.row)
        proxy=self.client.get(self.row['instance_name']+'-egress')
        original=proxy.remove.side_effect;proxy.remove.side_effect=docker.errors.APIError('delete failed')
        with self.assertRaises(docker.errors.APIError):self.adapter.reconcile_and_destroy(self.row)
        self.assertFalse(self.adapter.load(self.row)['closed'])
        self.assertEqual(len(self.client.nets),2)
        proxy.remove.side_effect=original
        self.assertTrue(self.adapter.reconcile_and_destroy(self.row)['creation_settled'])

    def test_foreign_proxy_blocks_all_deletion_before_browser_removal(self):
        self.adapter.create(self.row)
        self.client.get(self.row['instance_name']+'-egress').labels['agentone.execution']='foreign'
        with self.assertRaises(ValueError):self.adapter.reconcile_and_destroy(self.row)
        self.assertEqual(len(self.client.items),2)

    def test_replaced_browser_identity_is_rejected(self):
        self.adapter.create(self.row)
        self.client.get(self.row['instance_name']).id='replacement'
        with self.assertRaises(ValueError):self.adapter.reconcile_and_destroy(self.row)

    def test_missing_journal_does_not_prove_absent_create_settled(self):
        self.assertFalse(self.adapter.reconcile_and_destroy(self.row)['creation_settled'])

    def test_inflight_operation_lock_retains_capacity(self):
        with self.adapter.operation_lock(self.row):
            second=CompositeBrowser(self.tmp.name,self.client)
            self.assertEqual(second.reconcile_and_destroy(self.row),{'absent':False,'creation_settled':False})

    def test_foreign_journal_or_template_is_rejected(self):
        self.adapter.create(self.row)
        with self.assertRaises(ValueError):self.adapter.reconcile_and_destroy(self.row|{'execution_id':'foreign'})
        with self.assertRaises(ValueError):self.adapter.create(self.row|{'template':PROFILE|{'cpu':1}})

    def test_fixed_runtime_keeps_proxy_dns_and_sandbox_boundaries(self):
        compile(ONLINE_COMMAND,'<online-command>','exec');compile(ONLINE_SERVICE,'<online-service>','exec')
        self.assertIn('--proxy-bypass-list=<-loopback>',ONLINE_SERVICE)
        self.assertIn('--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE ',ONLINE_SERVICE)
        self.assertNotIn('--no-sandbox',ONLINE_SERVICE)
        self.assertNotIn('--ignore-certificate-errors',ONLINE_SERVICE)
        with self.assertRaises(ValueError):self.adapter.command(self.row,'https://arbitrary.example/')


class CompositeLedgerTests(unittest.TestCase):
    def test_publication_freeze_and_allocator_use_composite_total(self):
        fixture=managed_fixtures.ManagedResourceTests('test_freeze_includes_exact_template_and_budget_without_mutating_selection')
        fixture.setUp();self.addCleanup(fixture.doCleanups);self.addCleanup(fixture.tearDown)
        client=FakeDocker();adapter=CompositeBrowser(fixture.store.root,client)
        fixture.definition['adapter_sha256']=adapter.implementation_sha256
        with fixture.store.tx() as con:
            con.execute('UPDATE infra_template_versions SET runtime_kind=?,cpu=?,memory_mb=?,image_digest=?,profile_ref=?,network_policy=? WHERE id=?',
                ('container',2,832,PROFILE['image_digest'],PROFILE['profile_ref'],PROFILE['network_policy'],fixture.template_id))
            con.execute('UPDATE infra_providers SET runtime_kinds_json=? WHERE id=?',('["vm","container"]',fixture.provider['id']))
        fixture.coordinator=ManagedResources(fixture.store,{('browser-managed-v1','container'):adapter})
        fixture.start()
        response=fixture.acquire()
        self.assertTrue(response['ok'])
        budget=fixture.store.query('SELECT cpu,memory_mb FROM execution_resource_budgets')[0]
        self.assertEqual(budget,{'cpu':3,'memory_mb':1600})
        self.assertTrue(ResourceReaper(fixture.store,{('container','browser'):adapter}).release_execution(fixture.execution['id']))

    def test_real_ledger_keeps_aggregate_capacity_until_every_object_is_absent(self):
        fixture=ledger_fixtures.ResourceLedgerTests('test_create_claim_survives_restart_and_unknown_is_not_recreated')
        fixture.setUp();self.addCleanup(fixture.tearDown)
        store=fixture.store
        with store.tx() as con:
            con.execute('DELETE FROM execution_resource_budgets')
            con.execute('UPDATE infra_template_versions SET cpu=?,memory_mb=?,image_digest=?,profile_ref=?,network_policy=? WHERE id=?',
                (PROFILE['cpu'],PROFILE['memory_mb'],PROFILE['image_digest'],PROFILE['profile_ref'],PROFILE['network_policy'],'browser'))
        ledger=ResourceLedger(store)
        ledger.configure(fixture.execution,fixture.parent['id'],cpu=fixture.parent['cpu']+PROFILE['cpu'],
                         memory_mb=fixture.parent['memory_mb']+PROFILE['memory_mb'],max_children=1)
        row=ledger.claim_create(ledger.reserve(fixture.execution,'browser','browser')['id'])
        client=FakeDocker();adapter=CompositeBrowser(fixture.tmp.name,client)
        receipt=adapter.create(row|{'template':dict(PROFILE)})
        row=ledger.observe(row['id'],'exists',receipt['backend_instance_id'])
        reaper=ResourceReaper(store,{('container','browser'):adapter})
        proxy=client.get(row['instance_name']+'-egress');original=proxy.remove.side_effect
        proxy.remove.side_effect=docker.errors.APIError('held')
        self.assertFalse(reaper.release(row))
        held=store.query('SELECT state,cpu,memory_mb FROM capability_resource_leases WHERE id=?',(row['id'],))[0]
        self.assertEqual(held,{'state':'CLEANUP_FAILED','cpu':2,'memory_mb':832})
        proxy.remove.side_effect=original
        self.assertTrue(ResourceReaper(store,{('container','browser'):CompositeBrowser(fixture.tmp.name,client)}).release(row))
        self.assertEqual(store.query('SELECT state FROM capability_resource_leases WHERE id=?',(row['id'],))[0]['state'],'RELEASED')
