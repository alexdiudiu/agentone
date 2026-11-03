"""Sanitized final audit; SQL/configuration contents never leave the server."""
import hashlib
import json
from pathlib import Path
import subprocess

root = Path(__file__).resolve().parents[1]
digest = hashlib.sha256((root / 'deploy/v03/repair_cube_mysql.py').read_bytes()).hexdigest()
script = r'''
import json,subprocess,sys
from pathlib import Path
folder=Path('/opt/agent-one-lab/recovery/cube-mysql-20261027-033426/mysql-object-repair')
report=json.loads((folder/'FINAL-RESULT.json').read_text())
report['repair_script_sha256']=sys.argv[1]
def query(sql):
 return subprocess.run(['docker','exec','-i','cube-sandbox-mysql','sh','-c','export MYSQL_PWD="$MYSQL_ROOT_PASSWORD"; exec mysql --user=root --batch --skip-column-names'],input=sql,capture_output=True,text=True,timeout=90)
listed=query("SELECT table_schema,table_name FROM information_schema.tables WHERE ENGINE='InnoDB' AND table_schema NOT IN ('information_schema','performance_schema','sys');")
tables=[line.split('\t') for line in listed.stdout.splitlines()]
def quoted(value):return '`'+value.replace('`','``')+'`'
check=query('\n'.join('CHECK TABLE '+quoted(schema)+'.'+quoted(name)+' QUICK;' for schema,name in tables)) if listed.returncode==0 and tables else None
rows=[line.split('\t') for line in check.stdout.splitlines()] if check else []
statuses=[row[3] for row in rows if len(row)==4 and row[2]=='status']
force=query('SELECT @@innodb_force_recovery;')
report['mysql_quick_check']={'method':'SQL CHECK TABLE QUICK (mysqlcheck binary unavailable)',
 'table_count':len(tables),'status_count':len(statuses),'all_status_ok':bool(statuses) and all(s=='OK' for s in statuses),
 'exit_code':check.returncode if check else None,'innodb_force_recovery_zero':force.returncode==0 and force.stdout.strip()=='0',
 'passed':bool(check) and check.returncode==0 and len(statuses)==len(tables) and all(s=='OK' for s in statuses) and force.returncode==0 and force.stdout.strip()=='0',
 'scope':'quick structural checks; not a full media scan or independent disaster recovery'}
units=['cube-sandbox-control.target','cube-sandbox-cubelet','cube-sandbox-cube-proxy','cube-sandbox-coredns','cube-sandbox-cube-egress','cube-sandbox-cube-lifecycle-manager','cube-sandbox-minio','cube-sandbox-redis','cube-sandbox-mysql','cube-sandbox-cubeops','cube-sandbox-cubemaster','cube-sandbox-cube-templatecenter','cube-sandbox-cube-api','cube-sandbox-webui','agentone-provider-lab','agentone-console-lab','agentone-vm-broker']
report['final_services']={u:subprocess.run(['systemctl','is-active',u],capture_output=True,text=True).stdout.strip() for u in units}
report['failed_unit_names']=[line.split()[0] for line in subprocess.run(['systemctl','list-units','--failed','--plain','--no-legend','--no-pager'],capture_output=True,text=True).stdout.splitlines() if line.split()]
report['passed']=report['passed'] and report['mysql_quick_check']['passed'] and all(s=='active' for s in report['final_services'].values())
(folder/'FINAL-RESULT.json').write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps(report))
'''
result = subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8',
                         'root@192.168.12.215', 'python3 - ' + digest],
                        input=script, capture_output=True, text=True, timeout=180)
if result.returncode:
    raise SystemExit('Server audit failed; inspect server-local diagnostics')
report = json.loads(result.stdout)
(root / 'evidence/v03/v33-mysql-repair.json').write_text(json.dumps(report, indent=2) + '\n')
print(json.dumps(report, indent=2))
