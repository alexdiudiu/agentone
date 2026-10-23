#!/usr/bin/env python3
import json
import sqlite3
import subprocess
import sys
from pathlib import Path
from urllib.request import urlopen
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from provider.vm import VMAdapter

root=Path('/opt/agent-one-lab')
p=root/'evidence/p4'
with sqlite3.connect('/var/lib/agent-one-lab/provider.sqlite3') as con:
    active=con.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0]
with urlopen('http://127.0.0.1:18100/health') as r: health=json.load(r)
with urlopen('http://127.0.0.1:3000/sandboxes') as r:
    micro=[x['sandboxID'] for x in json.load(r) if x.get('metadata',{}).get('agentone.provider')=='agentone-single-node-p2']
report={'provider':health,'active_lease_count':active,'managed_microvms':micro,'vm_domains':VMAdapter().list_managed(),
        'vm_instance_directories':[x.name for x in Path('/var/lib/libvirt/images/agentone/instances').iterdir()],
        'task_containers':subprocess.check_output(['docker','ps','-aq','--filter','label=agentone.provider=single-node-p1'],text=True).splitlines(),
        'services':subprocess.check_output(['systemctl','is-active','agentone-provider-lab','agentone-vm-broker'],text=True).splitlines()}
for field in ('active_lease_count','managed_microvms','vm_domains','vm_instance_directories','task_containers'):
    assert not report[field],(field,report[field])
assert report['services']==['active','active']
assert health['version']=='0.4.0' and health['worker_heartbeat_age']<5
report['passed']=True
p.joinpath('final-health.json').write_text(json.dumps(report,indent=2)+'\n')
checks={}
for name in ('api-acceptance','fault-matrix','container-api-regression','microvm-api-regression','vm-api-regression','container-api-final-regression','legacy-idempotency'):
    result=json.loads(p.joinpath(name+'.json').read_text());assert result['passed'],name
    checks[name]={'passed':True,'groups':len(result.get('checks',[])),'revision':result.get('revision')}
summary={'passed':True,'final_revision':health['revision'],'full_matrix_baseline_revision':'7b733dab57ac3998',
         'final_change':'normalize default isolation field before request hash for pre-P4 idempotency compatibility; no runtime adapter changes',
         'checks':checks,'core_tests':22}
p.joinpath('release-validation.json').write_text(json.dumps(summary,indent=2)+'\n')
print('P4_FINAL_HEALTH_AND_EVIDENCE_PASS',health['revision'])
