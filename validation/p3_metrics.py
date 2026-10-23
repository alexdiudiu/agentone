#!/usr/bin/env python3
"""Export only P3 acceptance timing metadata, never credentials or database files."""
import json
import sqlite3
import statistics
from pathlib import Path

root = Path('/opt/agent-one-lab')
result = json.loads((root / 'evidence/p3/api-acceptance.json').read_text())
assert result['passed']
con = sqlite3.connect('/var/lib/agent-one-lab/provider.sqlite3')
con.row_factory = sqlite3.Row
rows = []
for eid in result['executions'][-10:]:
    execution = con.execute('SELECT state,request_json FROM infra_executions WHERE id=?', (eid,)).fetchone()
    assert execution['state'] == 'SUCCEEDED'
    assert json.loads(execution['request_json'])['runtime_kind'] == 'vm'
    events = con.execute('SELECT kind,detail,created_at FROM events WHERE execution_id=? ORDER BY seq', (eid,)).fetchall()
    times = {x['kind']: x['created_at'] for x in events}
    backend = next(json.loads(x['detail']) for x in events if x['kind'] == 'BACKEND_EVIDENCE')
    phases = {'queue': ('QUEUED','PROVISIONING'), 'provision': ('PROVISIONING','LEASE_READY'),
              'execution': ('RUNNING','COLLECTING'), 'collect': ('COLLECTING','SUCCEEDED'),
              'release': ('LEASE_RELEASING','LEASE_RELEASED'), 'total': ('QUEUED','LEASE_RELEASED')}
    rows.append({'execution_id': eid, 'boot_ms': backend['boot_ms'],
                 'seconds': {k: round(times[b]-times[a], 4) for k,(a,b) in phases.items()}})
con.close()
summary = {key: {'min': min(r['seconds'][key] for r in rows),
                 'median': round(statistics.median(r['seconds'][key] for r in rows),4),
                 'max': max(r['seconds'][key] for r in rows)} for key in rows[0]['seconds']}
target = root / 'evidence/p3/vm-ten-run-timings.json'
target.write_text(json.dumps({'count':len(rows), 'passed':True, 'conditions':'fresh VM per execution; downloaded base image already local; concurrency 1', 'summary_seconds':summary, 'executions':rows}, indent=2)+'\n')
print(json.dumps(summary))
