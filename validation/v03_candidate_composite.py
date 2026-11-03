"""Real composite lease/Chromium/Worker cleanup; candidate DB only."""
import argparse
import json
import os
from pathlib import Path
import time

from provider.adapter import DockerAdapter
from provider.browser_composite import CompositeBrowser, PROFILE
from provider.browser_adapter import sandbox_verified
from provider.db import Store
from provider.infra_configuration import configuration_hash
from provider.resource_ledger import ResourceLedger
from provider.worker import Worker


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--recover',action='store_true');args=parser.parse_args()
    root=Path(os.environ['PROVIDER_DATA']);store=Store(root);store.init()
    browser=CompositeBrowser(root);main_adapter=DockerAdapter()
    worker=Worker(store,{'container':main_adapter},capability_adapters={('container','browser'):browser})
    if args.recover:
        worker.recover()
        counts={'main_leases':len(store.query("SELECT id FROM runtime_leases WHERE state!='RELEASED'")),
                'child_leases':len(store.query("SELECT id FROM capability_resource_leases WHERE state!='RELEASED'")),
                'containers':len(main_adapter.list_managed()),
                'networks':len(browser.client.networks.list(filters={'label':'agentone.component=private-network'}))}
        report={'passed':not any(counts.values()),'separate_process':True,**counts}
        (root/'composite-recovery.json').write_text(json.dumps(report))
        if not report['passed']:raise RuntimeError('Composite recovery incomplete')
        return
    store.seed_users({'composite-check':{'role':'user','token':'c'*40}})
    with store.tx() as con:
        con.execute("INSERT INTO infra_providers VALUES('composite-provider','Candidate','local-sandbox-v1','candidate','[\"container\"]','ACTIVE','HEALTHY','composite-check',?)",(time.time(),))
        con.execute("INSERT INTO infra_registry_control VALUES('composite-provider',1,?,?,'{}')",(time.time(),configuration_hash()))
        con.execute("INSERT INTO infra_template_versions VALUES('composite-browser','composite-provider','Composite','1','container','browser',?,?,?,2,832,'READY','composite-check',?)",
            (PROFILE['image_digest'],PROFILE['profile_ref'],PROFILE['network_policy'],time.time()))
    results=[]
    for index,mode in enumerate(['normal','cancel','restart']):
        eid=store.submit('composite-check',{'task_kind':'csv_summary','runtime_kind':'container','timeout_seconds':300,'startup_delay_seconds':0},mode)
        _,parent=store.admit()
        main=main_adapter.create(parent);main.start()
        store.set_lease(parent['id'],'READY',main.id);store.transition(eid,'RUNNING')
        parent=store.query('SELECT * FROM runtime_leases WHERE id=?',(parent['id'],))[0]
        ledger=ResourceLedger(store)
        ledger.configure(eid,parent['id'],cpu=parent['cpu']+2,memory_mb=parent['memory_mb']+832,max_children=1)
        row=ledger.claim_create(ledger.reserve(eid,'managed:browser','composite-browser')['id'])
        receipt=browser.create(row|{'template':dict(PROFILE)})
        row=ledger.observe(row['id'],'exists',receipt['backend_instance_id'])
        browser.command(row,'navigate_fixture')
        page=browser.command(row,'extract_fixture')
        if page.get('title')!='Example Domain' or not 0<len(page.get('text',''))<=8192 or page.get('url')!='https://example.com/' or page.get('status')!=200:
            (root/'composite-page-diagnostic.json').write_text(json.dumps({'title_matches':page.get('title')=='Example Domain',
                'status':page.get('status'),'url_matches':page.get('url')=='https://example.com/',
                'public_title':page.get('title','')[:100],'public_url':page.get('url','')[:200],
                'text_length':len(page.get('text',''))}))
            raise ValueError('Public Browser proof failed')
        proof={'mode':mode,'public_title_matches':True,'public_http_status':page['status'],'public_text_nonempty':True,'aggregate_cpu':row['cpu'],'aggregate_memory_mb':row['memory_mb'],
               'journal_ready':browser.load(row)['ready']}
        if mode=='restart':
            proof['left_for_new_process_recovery']=True;results.append(proof);break
        if mode=='cancel':store.cancel(eid)
        if not worker.release(parent,mode):raise ValueError('Initial composite cleanup failed')
        store.transition(eid,'CANCELED' if mode=='cancel' else 'SUCCEEDED')
        proof['initial_cleanup_succeeded']=True;proof['journal_closed']=browser.load(row)['closed'];results.append(proof)
    (root/'composite-result.json').write_text(json.dumps({'passed':True,'cases':results,'models_called':0,
        'scope':'fixed public Chromium via real aggregate ledger; direct host candidate, not a guest Agent/tool gateway turn'}))


if __name__=='__main__':main()
